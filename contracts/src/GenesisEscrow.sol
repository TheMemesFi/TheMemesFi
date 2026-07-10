// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {CapacityReceipt} from "./libraries/CapacityReceipt.sol";
import {MeasuredTransfer} from "./libraries/MeasuredTransfer.sol";
import {V2Twap} from "./libraries/V2Twap.sol";
import {GenesisVerification} from "./libraries/GenesisVerification.sol";
import {GenesisSystemValidation} from "./libraries/GenesisSystemValidation.sol";

interface IGenesisVault {
    function basket() external view returns (address[5] memory);
    function systemCommitment() external view returns (bytes32);
    function configured() external view returns (bool);
    function metf() external view returns (address);
    function genesisEscrow() external view returns (address);
    function liquidityLock() external view returns (address);
    function positionManager() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
    function bootstrap(uint256[5] calldata maxAmounts) external returns (uint256[5] memory received);
}

interface IGenesisMETF is IERC20 {
    function vault() external view returns (address);
}

interface IGenesisZap {
    function vault() external view returns (address);
    function metf() external view returns (address);
    function feeCollector() external view returns (address);
    function weth() external view returns (address);
    function genesisEscrow() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
    function basket() external view returns (address[5] memory);
    function routes(uint256 index) external view returns (uint8 venue, address pool, uint24 fee, bytes32 poolCodehash);
    function computeRouteHash() external view returns (bytes32);
    function routeHash() external view returns (bytes32);
    function routesFinalized() external view returns (bool);
    function executeGenesisBasket(uint256[5] calldata minTokenOut) external payable returns (uint256[5] memory received);
}

interface IGenesisFeeCollector {
    function sourcesFinalized() external view returns (bool);
    function sourceMode(address source) external view returns (uint8);
    function totalProjectFeesReceived() external view returns (uint256);
    function recordProjectFee(uint256 amount) external payable;
}

interface IGenesisHook {
    function feeCollector() external view returns (address);
    function metfCurrency() external view returns (address);
}

interface IGenesisSeed {
    function founder() external view returns (address);
    function positionManager() external view returns (address);
    function lock() external view returns (address);
    function seedConfigHash() external view returns (bytes32);
    function requiredFounderNotional() external view returns (uint256);
    function vault() external view returns (address);
    function metf() external view returns (address);
    function zap() external view returns (address);
    function genesisEscrow() external view returns (address);
    function prefundedETH() external view returns (uint256);
}

interface IGenesisLock {
    function positionManager() external view returns (address);
    function seedEscrow() external view returns (address);
    function lockedTokenId() external view returns (uint256);
}

interface IGenesisPositionManager {
    function ownerOf(uint256 tokenId) external view returns (address);
}

/// @title GenesisEscrow
/// @notice Closed, non-custodial launch state machine for the immutable Phase-0 basket.
/// @dev No owner, upgrade, sweep or arbitrary-call surface exists. Constructor initcode is
///      deliberately independent of the cyclic Vault/METF/Zap/Seed deployment graph.
contract GenesisEscrow is ReentrancyGuard {
    using SafeERC20 for IERC20;

    enum State {
        Configured,
        Open,
        Committed,
        Executing,
        LiquidityPending,
        Finalized,
        Refund,
        Recovery
    }

    uint256 private constant GENESIS_TOTAL_SUPPLY = 1_000_000_000e18;
    uint256 private constant LOCKED_BOOTSTRAP_SHARES = 1_000_000;
    uint256 private constant WINDOW_DURATION = 72 hours;
    uint256 private constant COMMIT_GRACE = 1 hours;
    uint256 private constant LAUNCH_GRACE = 7 days;
    uint256 private constant TRANCHE_COOLDOWN = 12 minutes;
    uint256 private constant MIN_EXECUTION_SPAN = 2 hours;
    uint256 private constant REVEAL_DELAY_BLOCKS = 50;
    uint256 private constant REVEAL_EXPIRY_BLOCKS = 1_200;
    uint256 private constant MAX_FUTURE_TRANCHES = 20;
    uint256 private constant MAX_REFERENCE_RATE_X18 = type(uint256).max / 97;
    uint256 private constant REFUND_PUSH_GAS = 1_000_000;
    bytes32 private constant EMPTY_CODEHASH = keccak256("");

    address public setupAuthority;
    address public immutable opener;
    address public immutable keeper;
    address public immutable capacitySigner;
    address public immutable founder;
    uint256 public immutable minExecutableTranche;
    uint256 public immutable minRaise;
    uint256 public immutable maxRaise;
    uint256 public immutable perWalletCap;

    State public state;
    bool public systemConfigured;

    address public vault;
    address public metf;
    address public zap;
    address public feeCollector;
    address public hook;
    address public liquiditySeedEscrow;
    address public liquidityLock;
    address public positionManager;
    address public weth;

    bytes32 private vaultCodehash;
    bytes32 private metfCodehash;
    bytes32 private zapCodehash;
    bytes32 private feeCollectorCodehash;
    bytes32 private hookCodehash;
    bytes32 private liquiditySeedEscrowCodehash;
    bytes32 private liquidityLockCodehash;
    bytes32 private positionManagerCodehash;
    bytes32 private wethCodehash;
    bytes32 public routeHash;
    bytes32 public expectedSeedConfigHash;
    uint256 public requiredFounderNotional;

    address[5] private _basket;
    uint8[5] private _routeVenue;
    address[5] private _routePool;
    bytes32[5] private _routePoolCodehash;
    bool private hasV2Routes;

    uint64 public windowStart;
    uint64 public windowEnd;
    uint64 public commitDeadline;
    uint64 public launchDeadline;
    uint32 public v2StartTimestamp;
    uint32 public v2EndTimestamp;
    uint32 public observedEnd;
    V2Twap.Observation[5] private _v2Starts;
    V2Twap.Observation[5] private _v2Ends;
    uint256[5] public referenceRateX18;

    uint256 public activeCap;
    uint256 public totalCommittedETH;
    uint256 public trackedEthBalance;
    uint256 public reservedFee;
    uint256 public basketBudget;
    uint256 public totalExecutedETH;
    mapping(address user => uint256 amount) public userCommittedETH;
    mapping(uint256 nonce => bool used) public usedReceiptNonce;

    bytes32 public pendingTrancheCommitment;
    uint64 public pendingTrancheBlock;
    uint256 public trancheNonce;
    uint64 public firstSuccessfulTrancheAt;
    uint64 public lastSuccessfulTrancheAt;

    uint256[6] public refundRemainingUnits;
    mapping(address user => uint256[6] used) public refundUnitsUsed;
    uint256 public recoveryFeeRemainingUnits;
    mapping(address user => uint256 used) public recoveryFeeUnitsUsed;

    uint256 private genesisDistributableSupply;
    uint256 public processedMETFCommitmentUnits;
    mapping(address user => bool claimed) public metfClaimed;

    event Deposited(address indexed user, uint256 amount);
    event Withdrawn(address indexed user, uint256 amount);
    event GenesisCommitted(uint256 totalCommitted, uint256 reservedFee, uint256 basketBudget, uint32 observedEnd);
    event TrancheExecuted(uint256 indexed nonce, uint256 amount, uint256 totalExecuted);
    event LiquidityFinalized(uint256 indexed tokenId, uint256 projectFee);
    event RefundETHClaimed(address indexed user, address indexed receiver, uint256 units, uint256 amount);
    event RefundTokenClaimed(
        address indexed user, address indexed receiver, uint8 indexed leg, uint256 units, uint256 debit, uint256 credit
    );
    event METFClaimed(address indexed user, address indexed receiver, uint256 amount);
    event RecoveryFeeClaimed(address indexed user, address indexed receiver, uint256 units, uint256 amount);

    error ZeroAddress();
    error InvalidRole();
    error InvalidSystem();
    error InvalidCodehash();
    error OnlySetupAuthority();
    error OnlyOpener();
    error OnlyKeeper();
    error OnlySeed();
    error OnlySelf();
    error WrongState();
    error InvalidTime();
    error InvalidAmount();
    error CapExceeded();
    error TransferFailed();
    error MissingObservation();
    error InvalidReferenceRate();
    error PendingTranche();
    error NoPendingTranche();
    error InvalidCommitment();
    error RevealTooEarly();
    error RevealExpired();
    error Cooldown();
    error ExecutionSpan();
    error SlippageFloor();
    error InvalidTranche();
    error InvalidReceiver();
    error NothingToClaim();
    error InvalidClaimUnits();
    error NoClaimProgress();
    error BalanceIntegrity();
    error InvalidLiquidityLock();
    error FeeAccountingMismatch();

    constructor(
        address setupAuthority_,
        address opener_,
        address keeper_,
        address capacitySigner_,
        address founder_,
        uint256 minExecutableTranche_,
        uint256 maxRaise_
    ) {
        if (
            setupAuthority_ == address(0) || opener_ == address(0) || keeper_ == address(0)
                || capacitySigner_ == address(0) || founder_ == address(0)
        ) revert ZeroAddress();
        if (minExecutableTranche_ == 0 || maxRaise_ == 0) revert InvalidAmount();

        setupAuthority = setupAuthority_;
        opener = opener_;
        keeper = keeper_;
        capacitySigner = capacitySigner_;
        founder = founder_;
        minExecutableTranche = _alignUp(minExecutableTranche_, 5);
        uint256 requiredRaise = _alignUp(Math.mulDiv(minExecutableTranche, 1_000, 99, Math.Rounding.Ceil), 500);
        minRaise = Math.max(1 ether, requiredRaise);
        maxRaise = maxRaise_;
        perWalletCap = _alignDown(Math.min(0.5 ether, maxRaise_ / 10), 500);
        state = State.Configured;
    }

    receive() external payable {
        deposit();
    }

    function configureSystem(GenesisSystemValidation.SystemConfig calldata config) external {
        if (msg.sender != setupAuthority || setupAuthority == address(0)) revert OnlySetupAuthority();
        if (systemConfigured) revert InvalidSystem();
        GenesisSystemValidation.RouteSnapshot memory snapshot =
            GenesisSystemValidation.validateConfig(config, founder, address(this));

        vault = config.vault;
        metf = config.metf;
        zap = config.zap;
        feeCollector = config.feeCollector;
        hook = config.hook;
        liquiditySeedEscrow = config.liquiditySeedEscrow;
        liquidityLock = config.liquidityLock;
        positionManager = config.positionManager;
        vaultCodehash = config.vaultCodehash;
        metfCodehash = config.metfCodehash;
        zapCodehash = config.zapCodehash;
        feeCollectorCodehash = config.feeCollectorCodehash;
        hookCodehash = config.hookCodehash;
        liquiditySeedEscrowCodehash = config.liquiditySeedEscrowCodehash;
        liquidityLockCodehash = config.liquidityLockCodehash;
        positionManagerCodehash = config.positionManagerCodehash;
        routeHash = config.routesHash;
        expectedSeedConfigHash = config.seedConfigHash;
        requiredFounderNotional = snapshot.requiredFounderNotional;
        weth = snapshot.weth;
        wethCodehash = snapshot.wethCodehash;
        _basket = snapshot.basket;
        hasV2Routes = snapshot.hasV2;
        for (uint256 i; i < 5; ++i) {
            _routeVenue[i] = snapshot.venues[i];
            _routePool[i] = snapshot.pools[i];
            _routePoolCodehash[i] = snapshot.poolCodehashes[i];
        }

        systemConfigured = true;
        delete setupAuthority;
    }

    function open(CapacityReceipt.CapacityReceiptData calldata receipt, bytes calldata signature) external {
        if (msg.sender != opener) revert OnlyOpener();
        if (!systemConfigured || state != State.Configured) revert WrongState();
        _requireSystemReady();
        _authenticate(receipt, signature);
        if (maxRaise < minRaise || perWalletCap == 0 || receipt.cap % 500 != 0 || requiredFounderNotional == 0) {
            revert InvalidAmount();
        }
        if (IGenesisSeed(liquiditySeedEscrow).prefundedETH() < receipt.founderNotional) revert InvalidAmount();

        usedReceiptNonce[receipt.nonce] = true;
        activeCap = receipt.cap;
        uint256 start = block.timestamp;
        uint256 end = start + WINDOW_DURATION;
        uint256 commitEnd = end + COMMIT_GRACE;
        uint256 launchEnd = end + LAUNCH_GRACE;
        if (launchEnd > type(uint32).max) revert InvalidTime();
        windowStart = uint64(start);
        windowEnd = uint64(end);
        commitDeadline = uint64(commitEnd);
        launchDeadline = uint64(launchEnd);
        state = State.Open;
    }

    function deposit() public payable nonReentrant {
        if (state != State.Open || block.timestamp >= windowEnd) revert WrongState();
        if (msg.value == 0 || msg.value % 500 != 0) revert InvalidAmount();
        uint256 userTotal = userCommittedETH[msg.sender] + msg.value;
        uint256 total = totalCommittedETH + msg.value;
        if (userTotal > perWalletCap || total > activeCap) revert CapExceeded();
        userCommittedETH[msg.sender] = userTotal;
        totalCommittedETH = total;
        trackedEthBalance += msg.value;
        emit Deposited(msg.sender, msg.value);
    }

    function withdraw(uint256 amount) external nonReentrant {
        if (state != State.Open || block.timestamp >= windowEnd) revert WrongState();
        if (amount == 0 || amount % 500 != 0 || amount > userCommittedETH[msg.sender]) revert InvalidAmount();
        userCommittedETH[msg.sender] -= amount;
        totalCommittedETH -= amount;
        trackedEthBalance -= amount;
        (bool sent,) = payable(msg.sender).call{value: amount}("");
        if (!sent) revert TransferFailed();
        emit Withdrawn(msg.sender, amount);
    }

    function checkpointV2Start() external {
        if (state != State.Open || !hasV2Routes) revert WrongState();
        uint256 timestamp = block.timestamp;
        if (timestamp < uint256(windowEnd) - 3_600 || timestamp > uint256(windowEnd) - 2_100) {
            revert InvalidTime();
        }
        V2Twap.Observation[5] memory captured;
        for (uint256 i; i < 5; ++i) {
            if (_routeVenue[i] == 1) captured[i] = V2Twap.checkpoint(_routePool[i]);
        }
        for (uint256 i; i < 5; ++i) {
            if (_routeVenue[i] == 1) _v2Starts[i] = captured[i];
        }
        v2StartTimestamp = uint32(timestamp);
    }

    function checkpointV2End() external {
        if (state != State.Open || !hasV2Routes) revert WrongState();
        uint256 timestamp = block.timestamp;
        if (timestamp < uint256(windowEnd) - 300 || timestamp > windowEnd) revert InvalidTime();
        V2Twap.Observation[5] memory captured;
        for (uint256 i; i < 5; ++i) {
            if (_routeVenue[i] == 1) captured[i] = V2Twap.checkpoint(_routePool[i]);
        }
        for (uint256 i; i < 5; ++i) {
            if (_routeVenue[i] == 1) _v2Ends[i] = captured[i];
        }
        v2EndTimestamp = uint32(timestamp);
    }

    function commit(CapacityReceipt.CapacityReceiptData calldata receipt, bytes calldata signature) external {
        _authenticate(receipt, signature);
        if (state != State.Open || block.timestamp < windowEnd || block.timestamp > commitDeadline) {
            revert WrongState();
        }
        usedReceiptNonce[receipt.nonce] = true;

        if (
            totalCommittedETH < minRaise || receipt.cap % 500 != 0 || receipt.cap > activeCap
                || totalCommittedETH > receipt.cap
                || IGenesisSeed(liquiditySeedEscrow).prefundedETH() < receipt.founderNotional
        ) {
            _enterRefund();
            return;
        }
        if (hasV2Routes && (v2StartTimestamp == 0 || v2EndTimestamp == 0)) {
            _enterRefund();
            return;
        }

        activeCap = receipt.cap;
        uint32 end = hasV2Routes ? v2EndTimestamp : uint32(windowEnd);
        observedEnd = end;
        for (uint8 i; i < 5; ++i) {
            if (_routePool[i].codehash != _routePoolCodehash[i]) revert InvalidSystem();
            try this.computeReferenceRate(i, end) returns (uint256 rate) {
                if (rate == 0 || rate > MAX_REFERENCE_RATE_X18) {
                    _enterRefund();
                    return;
                }
                referenceRateX18[i] = rate;
            } catch {
                _enterRefund();
                return;
            }
        }
        reservedFee = totalCommittedETH / 100;
        basketBudget = totalCommittedETH - reservedFee;
        if (basketBudget % 5 != 0 || basketBudget / 10 < minExecutableTranche) revert InvalidAmount();
        state = State.Committed;
        emit GenesisCommitted(totalCommittedETH, reservedFee, basketBudget, end);
    }

    function computeReferenceRate(uint8 index, uint32 end) external view returns (uint256 rate) {
        if (msg.sender != address(this)) revert OnlySelf();
        if (index >= 5) revert InvalidSystem();
        if (_routeVenue[index] == 1) {
            rate = GenesisVerification.v2Rate(_routePool[index], weth, _basket[index], _v2Starts[index], _v2Ends[index]);
        } else {
            if (block.timestamp < end || block.timestamp - end > type(uint32).max) revert InvalidTime();
            rate = GenesisVerification.v3Rate(_routePool[index], weth, _basket[index], uint32(block.timestamp - end));
        }
    }

    function commitTranche(bytes32 commitment) external {
        if (msg.sender != keeper) revert OnlyKeeper();
        if (state < State.Committed || state > State.Executing) revert WrongState();
        if (block.timestamp >= launchDeadline) revert InvalidTime();
        if (pendingTrancheCommitment != bytes32(0)) revert PendingTranche();
        if (commitment == bytes32(0) || block.number > type(uint64).max) revert InvalidCommitment();
        pendingTrancheCommitment = commitment;
        pendingTrancheBlock = uint64(block.number);
    }

    function executeTranche(uint256 amount, uint256[5] calldata minOut, bytes32 salt) external nonReentrant {
        if (msg.sender != keeper) revert OnlyKeeper();
        if (state < State.Committed || state > State.Executing) revert WrongState();
        if (block.timestamp >= launchDeadline) revert InvalidTime();
        bytes32 commitment = pendingTrancheCommitment;
        if (commitment == bytes32(0)) revert NoPendingTranche();
        uint256 revealBlock = pendingTrancheBlock;
        if (block.number < revealBlock + REVEAL_DELAY_BLOCKS) revert RevealTooEarly();
        if (block.number >= revealBlock + REVEAL_EXPIRY_BLOCKS) revert RevealExpired();
        if (
            commitment
                != keccak256(
                    abi.encode(
                        block.chainid, address(this), routeHash, trancheNonce, totalExecutedETH, amount, minOut, salt
                    )
                )
        ) revert InvalidCommitment();

        uint256 remaining = basketBudget - totalExecutedETH;
        _validateTranche(amount, remaining);
        _validateMinOut(amount, minOut);
        if (lastSuccessfulTrancheAt != 0 && block.timestamp < lastSuccessfulTrancheAt + TRANCHE_COOLDOWN) {
            revert Cooldown();
        }
        if (amount == remaining && firstSuccessfulTrancheAt != 0) {
            if (block.timestamp < firstSuccessfulTrancheAt + MIN_EXECUTION_SPAN) revert ExecutionSpan();
        }

        uint256[5] memory beforeBalances = _snapshotBalances();
        delete pendingTrancheCommitment;
        delete pendingTrancheBlock;
        uint256 executedNonce = trancheNonce;
        trancheNonce = executedNonce + 1;
        totalExecutedETH += amount;
        trackedEthBalance -= amount;
        uint256[5] memory received = IGenesisZap(zap).executeGenesisBasket{value: amount}(minOut);
        for (uint256 i; i < 5; ++i) {
            uint256 afterBalance = MeasuredTransfer.balanceOf(_basket[i], address(this));
            if (received[i] == 0 || afterBalance != beforeBalances[i] + received[i]) revert BalanceIntegrity();
        }

        if (firstSuccessfulTrancheAt == 0) firstSuccessfulTrancheAt = uint64(block.timestamp);
        lastSuccessfulTrancheAt = uint64(block.timestamp);
        state = State.Executing;
        emit TrancheExecuted(executedNonce, amount, totalExecutedETH);
        if (totalExecutedETH == basketBudget) _bootstrapVault();
    }

    function expireTranche() external {
        if (state < State.Committed || state > State.Executing) revert WrongState();
        if (pendingTrancheCommitment == bytes32(0)) revert NoPendingTranche();
        if (block.number < uint256(pendingTrancheBlock) + REVEAL_EXPIRY_BLOCKS) revert RevealTooEarly();
        delete pendingTrancheCommitment;
        delete pendingTrancheBlock;
        ++trancheNonce;
    }

    function enterRefund() external {
        bool eligible;
        if (state == State.Open && block.timestamp >= windowEnd) {
            eligible = totalCommittedETH < minRaise || (hasV2Routes && (v2StartTimestamp == 0 || v2EndTimestamp == 0))
                || block.timestamp > commitDeadline;
        } else if ((state == State.Committed || state == State.Executing) && block.timestamp >= launchDeadline) {
            eligible = true;
        }
        if (!eligible) revert WrongState();
        _enterRefund();
    }

    function enterRecovery() external {
        if (state != State.LiquidityPending || block.timestamp < launchDeadline) revert WrongState();
        state = State.Recovery;
        recoveryFeeRemainingUnits = totalCommittedETH;
    }

    function finalizeLiquidity(uint256 tokenId) external nonReentrant {
        if (msg.sender != liquiditySeedEscrow) revert OnlySeed();
        if (state != State.LiquidityPending || block.timestamp >= launchDeadline) revert WrongState();
        _requireCodehash(liquidityLock, liquidityLockCodehash);
        _requireCodehash(positionManager, positionManagerCodehash);
        _requireCodehash(feeCollector, feeCollectorCodehash);
        if (
            tokenId == 0 || IGenesisLock(liquidityLock).lockedTokenId() != tokenId
                || IGenesisPositionManager(positionManager).ownerOf(tokenId) != liquidityLock
        ) revert InvalidLiquidityLock();

        uint256 fee = reservedFee;
        uint256 beforeCounter = IGenesisFeeCollector(feeCollector).totalProjectFeesReceived();
        state = State.Finalized;
        trackedEthBalance -= fee;
        IGenesisFeeCollector(feeCollector).recordProjectFee{value: fee}(fee);
        if (IGenesisFeeCollector(feeCollector).totalProjectFeesReceived() != beforeCounter + fee) {
            revert FeeAccountingMismatch();
        }
        emit LiquidityFinalized(tokenId, fee);
    }

    function claimRefundETH(address receiver) external nonReentrant returns (uint256 amount) {
        if (state != State.Refund) revert WrongState();
        _requireReceiver(receiver);
        uint256 committed = userCommittedETH[msg.sender];
        uint256 used = refundUnitsUsed[msg.sender][0];
        if (committed <= used) revert NothingToClaim();
        uint256 units = committed - used;
        uint256 denominator = refundRemainingUnits[0];
        amount = Math.mulDiv(trackedEthBalance, units, denominator);
        if (amount == 0) revert NoClaimProgress();

        refundUnitsUsed[msg.sender][0] = committed;
        refundRemainingUnits[0] = denominator - units;
        trackedEthBalance -= amount;
        (bool sent,) = payable(receiver).call{value: amount}("");
        if (!sent) revert TransferFailed();
        emit RefundETHClaimed(msg.sender, receiver, units, amount);
    }

    function previewRefundToken(address user, uint8 leg, uint256 units)
        external
        view
        returns (bool queryable, uint256 availableUnits, uint256 remainingUnits, uint256 payout)
    {
        if (leg >= 5 || units == 0) revert InvalidClaimUnits();
        uint256 committed = userCommittedETH[user];
        uint256 used = refundUnitsUsed[user][uint256(leg) + 1];
        availableUnits = committed - used;
        if (units > availableUnits) revert InvalidClaimUnits();
        remainingUnits = refundRemainingUnits[uint256(leg) + 1];
        uint256 balance;
        (queryable, balance) = MeasuredTransfer.tryBalanceOf(_basket[leg], address(this));
        if (queryable && remainingUnits != 0) payout = Math.mulDiv(balance, units, remainingUnits);
    }

    function claimRefundToken(uint8 leg, uint256 units, address receiver, uint256 minNet)
        external
        nonReentrant
        returns (uint256 debit, uint256 credit)
    {
        if (state != State.Refund) revert WrongState();
        _requireReceiver(receiver);
        if (leg >= 5 || units == 0) revert InvalidClaimUnits();
        address token = _basket[leg];
        uint256 balanceBefore;
        uint256 payout;
        {
            uint256 asset = uint256(leg) + 1;
            uint256 committed = userCommittedETH[msg.sender];
            uint256 used = refundUnitsUsed[msg.sender][asset];
            if (units > committed - used) revert InvalidClaimUnits();
            uint256 denominator = refundRemainingUnits[asset];
            if (denominator == 0) revert NothingToClaim();
            bool queryable;
            (queryable, balanceBefore) = MeasuredTransfer.tryBalanceOf(token, address(this));
            if (!queryable) revert NoClaimProgress();
            payout = Math.mulDiv(balanceBefore, units, denominator);
            if (payout == 0) revert NoClaimProgress();

            refundUnitsUsed[msg.sender][asset] = used + units;
            refundRemainingUnits[asset] = denominator - units;
        }
        try this.executeRefundTokenPush{gas: REFUND_PUSH_GAS}(token, receiver, payout, minNet) returns (
            uint256 measuredDebit, uint256 measuredCredit
        ) {
            debit = measuredDebit;
            credit = measuredCredit;
        } catch {
            revert NoClaimProgress();
        }
        _requireSelectedPostClaimBalance(token, balanceBefore, debit);
        emit RefundTokenClaimed(msg.sender, receiver, leg, units, debit, credit);
    }

    function executeRefundTokenPush(address token, address receiver, uint256 amount, uint256 minNet)
        external
        returns (uint256 debit, uint256 credit)
    {
        if (msg.sender != address(this)) revert OnlySelf();
        MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(token, receiver, amount);
        if (result.debit != amount || result.credit == 0 || result.credit < minNet) revert NoClaimProgress();
        return (result.debit, result.credit);
    }

    function claimMETF(address receiver) external nonReentrant returns (uint256 amount) {
        if (state != State.Finalized && state != State.Recovery) revert WrongState();
        _requireReceiver(receiver);
        uint256 units = userCommittedETH[msg.sender];
        if (units == 0 || metfClaimed[msg.sender]) revert NothingToClaim();
        metfClaimed[msg.sender] = true;
        processedMETFCommitmentUnits += units;
        amount = Math.mulDiv(genesisDistributableSupply, units, totalCommittedETH);
        if (amount != 0) IERC20(metf).safeTransfer(receiver, amount);
        if (processedMETFCommitmentUnits == totalCommittedETH) {
            uint256 dust = IERC20(metf).balanceOf(address(this));
            if (dust != 0) IERC20(metf).safeTransfer(liquidityLock, dust);
        }
        emit METFClaimed(msg.sender, receiver, amount);
    }

    function claimRecoveryFee(address receiver) external nonReentrant returns (uint256 amount) {
        if (state != State.Recovery) revert WrongState();
        _requireReceiver(receiver);
        uint256 committed = userCommittedETH[msg.sender];
        uint256 used = recoveryFeeUnitsUsed[msg.sender];
        if (committed <= used) revert NothingToClaim();
        uint256 units = committed - used;
        uint256 denominator = recoveryFeeRemainingUnits;
        amount = Math.mulDiv(trackedEthBalance, units, denominator);
        if (amount == 0) revert NoClaimProgress();
        recoveryFeeUnitsUsed[msg.sender] = committed;
        recoveryFeeRemainingUnits = denominator - units;
        trackedEthBalance -= amount;
        (bool sent,) = payable(receiver).call{value: amount}("");
        if (!sent) revert TransferFailed();
        emit RecoveryFeeClaimed(msg.sender, receiver, units, amount);
    }

    function basket() external view returns (address[5] memory) {
        return _basket;
    }

    function activeFounderNotional() external view returns (uint256) {
        return requiredFounderNotional;
    }

    function _authenticate(CapacityReceipt.CapacityReceiptData calldata receipt, bytes calldata signature)
        internal
        view
    {
        CapacityReceipt.StaticRules memory rules = CapacityReceipt.StaticRules({
            expectedGenesis: address(this),
            expectedRoutesHash: routeHash,
            expectedSeedConfigHash: expectedSeedConfigHash,
            expectedFounderNotional: requiredFounderNotional,
            expectedSigner: capacitySigner,
            minRaise: minRaise,
            maxRaise: maxRaise
        });
        GenesisVerification.authenticate(receipt, signature, rules, usedReceiptNonce[receipt.nonce]);
    }

    function _validateTranche(uint256 amount, uint256 remaining) internal view {
        if (amount == 0 || amount % 5 != 0 || amount > remaining || amount < minExecutableTranche) {
            revert InvalidTranche();
        }
        uint256 maxTranche = _alignDown(basketBudget / 10, 5);
        if (amount > maxTranche) revert InvalidTranche();
        uint256 afterAmount = remaining - amount;
        if (afterAmount != 0) {
            uint256 minNormal = _alignUp(Math.mulDiv(basketBudget, 5, 100, Math.Rounding.Ceil), 5);
            minNormal = Math.max(minNormal, minExecutableTranche);
            if (amount < minNormal || !_isRemainderReachable(afterAmount, minNormal, maxTranche)) {
                revert InvalidTranche();
            }
        }
    }

    function _isRemainderReachable(uint256 remainder, uint256 minNormal, uint256 maxTranche)
        internal
        view
        returns (bool)
    {
        uint256 finalMinimum = minExecutableTranche;
        if (remainder < finalMinimum) return false;
        uint256 excessOverFinal = remainder - finalMinimum;
        for (uint256 count = 1; count <= MAX_FUTURE_TRANCHES; ++count) {
            if (count > 1 && minNormal > excessOverFinal / (count - 1)) return false;
            if (Math.ceilDiv(remainder, count) <= maxTranche) return true;
        }
        return false;
    }

    function _validateMinOut(uint256 amount, uint256[5] calldata minOut) internal view {
        uint256 leg = amount / 5;
        for (uint256 i; i < 5; ++i) {
            uint256 rate = referenceRateX18[i];
            if (rate == 0 || rate > MAX_REFERENCE_RATE_X18) revert InvalidReferenceRate();
            if (minOut[i] < Math.mulDiv(leg, rate * 97, 1e20)) revert SlippageFloor();
        }
    }

    function _bootstrapVault() internal {
        uint256[5] memory balances = _snapshotBalances();
        for (uint256 i; i < 5; ++i) {
            if (balances[i] == 0) revert BalanceIntegrity();
            IERC20(_basket[i]).forceApprove(vault, balances[i]);
        }
        IGenesisVault(vault).bootstrap(balances);
        for (uint256 i; i < 5; ++i) {
            IERC20(_basket[i]).forceApprove(vault, 0);
            if (MeasuredTransfer.balanceOf(_basket[i], address(this)) != 0) revert BalanceIntegrity();
        }
        uint256 supply = IERC20(metf).totalSupply();
        if (
            supply != GENESIS_TOTAL_SUPPLY || IERC20(metf).balanceOf(liquidityLock) != LOCKED_BOOTSTRAP_SHARES
                || IERC20(metf).balanceOf(address(this)) != GENESIS_TOTAL_SUPPLY - LOCKED_BOOTSTRAP_SHARES
                || trackedEthBalance != reservedFee
        ) revert BalanceIntegrity();
        genesisDistributableSupply = GENESIS_TOTAL_SUPPLY - LOCKED_BOOTSTRAP_SHARES;
        state = State.LiquidityPending;
    }

    function _enterRefund() internal {
        state = State.Refund;
        delete pendingTrancheCommitment;
        delete pendingTrancheBlock;
        for (uint256 i; i < 6; ++i) {
            refundRemainingUnits[i] = totalCommittedETH;
        }
    }

    function _snapshotBalances() internal view returns (uint256[5] memory balances) {
        for (uint256 i; i < 5; ++i) {
            balances[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
    }

    function _requireSelectedPostClaimBalance(address token, uint256 balanceBefore, uint256 debit) internal view {
        (bool queryable, uint256 balanceAfter) = MeasuredTransfer.tryBalanceOf(token, address(this));
        if (!queryable || balanceAfter != balanceBefore - debit) revert BalanceIntegrity();
    }

    function _requireSystemReady() internal view {
        GenesisSystemValidation.SystemConfig memory system = GenesisSystemValidation.SystemConfig({
            vault: vault,
            metf: metf,
            zap: zap,
            feeCollector: feeCollector,
            hook: hook,
            liquiditySeedEscrow: liquiditySeedEscrow,
            liquidityLock: liquidityLock,
            positionManager: positionManager,
            vaultCodehash: vaultCodehash,
            metfCodehash: metfCodehash,
            zapCodehash: zapCodehash,
            feeCollectorCodehash: feeCollectorCodehash,
            hookCodehash: hookCodehash,
            liquiditySeedEscrowCodehash: liquiditySeedEscrowCodehash,
            liquidityLockCodehash: liquidityLockCodehash,
            positionManagerCodehash: positionManagerCodehash,
            routesHash: routeHash,
            seedConfigHash: expectedSeedConfigHash
        });
        GenesisSystemValidation.RuntimeConfig memory runtime = GenesisSystemValidation.RuntimeConfig({
            genesis: address(this),
            founder: founder,
            system: system,
            weth: weth,
            wethCodehash: wethCodehash,
            requiredFounderNotional: requiredFounderNotional,
            venues: _routeVenue,
            pools: _routePool,
            poolCodehashes: _routePoolCodehash
        });
        GenesisSystemValidation.validateReady(runtime);
    }

    function _requireCodehash(address target, bytes32 expected) internal view {
        if (
            target == address(0) || expected == bytes32(0) || expected == EMPTY_CODEHASH || target.code.length == 0
                || target.codehash != expected
        ) revert InvalidCodehash();
    }

    function _requireReceiver(address receiver) internal view {
        if (receiver == address(0) || receiver == address(this)) revert InvalidReceiver();
    }

    function _alignUp(uint256 value, uint256 unit) internal pure returns (uint256) {
        uint256 remainder = value % unit;
        return remainder == 0 ? value : value + unit - remainder;
    }

    function _alignDown(uint256 value, uint256 unit) internal pure returns (uint256) {
        return value - value % unit;
    }
}
