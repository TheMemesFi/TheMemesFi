// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IAllowanceTransfer} from "permit2/src/interfaces/IAllowanceTransfer.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {IPositionManager} from "@uniswap/v4-periphery/src/interfaces/IPositionManager.sol";
import {PositionInfo, PositionInfoLibrary} from "@uniswap/v4-periphery/src/libraries/PositionInfoLibrary.sol";
import {Actions} from "@uniswap/v4-periphery/src/libraries/Actions.sol";

import {LiquidityLock} from "./LiquidityLock.sol";
import {LiquiditySeedValidation} from "./libraries/LiquiditySeedValidation.sol";

interface ISeedPositionManager is IPositionManager {
    function permit2() external view returns (IAllowanceTransfer);
}

interface ISeedVault {
    function basket() external view returns (address[5] memory);
    function bootstrapped() external view returns (bool);
    function bootstrapReceived(address token) external view returns (uint256);
    function totalDeferredUnits(address token) external view returns (uint256);
    function seedMint(uint256[5] calldata maxAmounts, address receiver)
        external
        returns (uint256 shares, uint256[5] memory received, uint256[5] memory proportionalAmounts);
}

interface ISeedZap {
    function executeSeedBasket(uint256[5] calldata minTokenOut) external payable returns (uint256[5] memory received);
}

interface ISeedGenesis {
    function state() external view returns (uint8);
    function activeFounderNotional() external view returns (uint256);
    function basketBudget() external view returns (uint256);
    function totalExecutedETH() external view returns (uint256);
    function launchDeadline() external view returns (uint64);
    function finalizeLiquidity(uint256 tokenId) external;
}

/// @title LiquiditySeedEscrow
/// @notice Holds tracked Founder ETH and derives the launch pool only from the final measured Genesis state.
/// @dev Only immutable policy is precommitted. Price, minima, shares, liquidity and exact debts are derived atomically.
contract LiquiditySeedEscrow is ReentrancyGuard {
    using SafeERC20 for IERC20;
    using PoolIdLibrary for PoolKey;
    using PositionInfoLibrary for PositionInfo;

    uint24 public constant LP_FEE = 3_000;
    int24 public constant TICK_SPACING = 60;
    int24 public constant TICK_LOWER = -887_220;
    int24 public constant TICK_UPPER = 887_220;
    uint16 public constant MAX_SEED_SLIPPAGE_BPS = 300;
    uint16 public constant VALUATION_HAIRCUT_BPS = 300;
    bytes32 private constant EMPTY_CODEHASH = keccak256("");

    bytes32 public constant SEED_POOL_KEY_TYPEHASH = keccak256(
        "SeedPoolKey(address currency0,address currency1,uint24 fee,int24 tickSpacing,address hooks,bytes32 poolId)"
    );
    bytes32 public constant SEED_CODEHASHES_TYPEHASH = keccak256(
        "SeedCodehashes(bytes32 seedEscrowCodehash,bytes32 genesisEscrowCodehash,bytes32 vaultCodehash,bytes32 metfCodehash,bytes32 zapCodehash,bytes32 feeHookCodehash,bytes32 positionManagerCodehash,bytes32 poolManagerCodehash,bytes32 permit2Codehash,bytes32 liquidityLockCodehash)"
    );
    bytes32 public constant SEED_SYSTEM_TYPEHASH = keccak256(
        "SeedSystem(uint256 chainId,address seedEscrow,address founder,address genesisEscrow,address vault,address metf,address zap,address feeHook,address positionManager,address poolManager,address permit2,address liquidityLock,bytes32 routesHash,bytes32 poolKeyHash,bytes32 codehashesHash)"
    );
    bytes32 public constant SEED_POLICY_TYPEHASH = keccak256(
        "SeedPolicy(uint256 basketEth,uint256 lpNativeBudget,uint256 founderNotional,uint16 maxSeedSlippageBps,uint16 valuationHaircutBps,uint24 lpFee,int24 tickSpacing,int24 tickLower,int24 tickUpper)"
    );
    bytes32 public constant SEED_CONFIG_TYPEHASH = keccak256("SeedConfig(bytes32 systemHash,bytes32 policyHash)");

    struct SystemConfig {
        address genesisEscrow;
        address vault;
        address metf;
        address zap;
        address feeHook;
        bytes32 genesisEscrowCodehash;
        bytes32 vaultCodehash;
        bytes32 metfCodehash;
        bytes32 zapCodehash;
        bytes32 feeHookCodehash;
        bytes32 routesHash;
    }

    struct SeedPolicy {
        uint256 basketEth;
        uint256 lpNativeBudget;
    }

    struct SeedSnapshot {
        uint256 ethBalance;
        uint256 metfBalance;
        uint256 lockMetfBalance;
        uint256 positionManagerEthBalance;
        address[5] basketAssets;
        uint256[5] basketBalances;
    }

    address public setupAuthority;
    address public immutable founder;
    ISeedPositionManager public immutable positionManager;
    IPoolManager public immutable poolManager;
    IAllowanceTransfer public immutable permit2;
    LiquidityLock public immutable lock;
    bytes32 public immutable positionManagerCodehash;
    bytes32 public immutable poolManagerCodehash;
    bytes32 public immutable permit2Codehash;
    bytes32 public immutable liquidityLockCodehash;

    address public genesisEscrow;
    address public vault;
    address public metf;
    address public zap;
    address public feeHook;
    bytes32 public genesisEscrowCodehash;
    bytes32 public vaultCodehash;
    bytes32 public metfCodehash;
    bytes32 public zapCodehash;
    bytes32 public feeHookCodehash;
    bytes32 public routesHash;

    uint256 public basketEth;
    uint256 public lpNativeBudget;
    uint256 public requiredFounderNotional;
    bytes32 public seedConfigHash;

    uint256 public conservativeNavX128;
    uint160 public sqrtPriceX96;
    int24 public initialTick;
    uint128 public liquidity;
    uint256 public lpNative;
    uint256 public lpMetf;
    uint256 public prefundedETH;
    uint256 public positionTokenId;
    bool public seedConfigCommitted;
    bool public systemConfigured;
    bool public seeded;

    uint256[5] private _lastMinTokenOut;
    uint256[5] private _lastAcquired;
    uint256[5] private _lastDeposited;

    event SeedPolicyCommitted(bytes32 indexed seedConfigHash, uint256 basketEth, uint256 lpNativeBudget);
    event SystemConfigured(address indexed genesisEscrow, address indexed vault, address indexed zap);
    event FounderSeedFunded(uint256 amount, uint256 totalPrefunded);
    event FounderSeedUnfunded(uint256 amount);
    event LiquiditySeeded(
        uint256 indexed tokenId,
        uint256 seedShares,
        uint160 sqrtPriceX96,
        uint128 liquidity,
        uint256 lpNative,
        uint256 lpMetf,
        uint256 unusedNative
    );
    event FounderSeedRecovered(uint256 amount);

    error ZeroAddress();
    error InvalidContract();
    error InvalidSystem();
    error InvalidSeedConfig();
    error OnlySetupAuthority();
    error OnlyFounder();
    error SeedConfigAlreadyCommitted();
    error SystemAlreadyConfigured();
    error SystemNotConfigured();
    error InvalidFunding();
    error WrongGenesisState();
    error InvalidReceiver();
    error DirectEthUnsupported();
    error AlreadySeeded();
    error CodehashChanged();
    error BalanceIntegrity();
    error InvalidPosition();
    error AllowanceNotCleared();
    error TransferFailed();

    constructor(address setupAuthority_, address founder_, address positionManager_) {
        if (setupAuthority_ == address(0) || founder_ == address(0) || positionManager_ == address(0)) {
            revert ZeroAddress();
        }
        if (positionManager_.code.length == 0) revert InvalidContract();
        setupAuthority = setupAuthority_;
        founder = founder_;
        positionManager = ISeedPositionManager(positionManager_);
        positionManagerCodehash = positionManager_.codehash;

        IPoolManager manager = ISeedPositionManager(positionManager_).poolManager();
        IAllowanceTransfer permit2_ = ISeedPositionManager(positionManager_).permit2();
        if (address(manager) == address(0) || address(manager).code.length == 0) revert InvalidContract();
        if (address(permit2_) == address(0) || address(permit2_).code.length == 0) revert InvalidContract();
        poolManager = manager;
        permit2 = permit2_;
        poolManagerCodehash = address(manager).codehash;
        permit2Codehash = address(permit2_).codehash;

        LiquidityLock deployedLock = new LiquidityLock(positionManager_, address(this));
        lock = deployedLock;
        liquidityLockCodehash = address(deployedLock).codehash;
    }

    receive() external payable {
        revert DirectEthUnsupported();
    }

    function commitSeedConfig(SystemConfig calldata system, SeedPolicy calldata policy) external {
        _onlySetupAuthority();
        if (seedConfigCommitted) revert SeedConfigAlreadyCommitted();
        _storeSystem(system);
        LiquiditySeedValidation.validateCommitGraph(_graphConfig());
        uint256 founderNotional = LiquiditySeedValidation.validatePolicy(policy.basketEth, policy.lpNativeBudget);
        bytes32 configHash = _seedConfigHash(system, policy, founderNotional);

        basketEth = policy.basketEth;
        lpNativeBudget = policy.lpNativeBudget;
        requiredFounderNotional = founderNotional;
        seedConfigHash = configHash;
        seedConfigCommitted = true;
        emit SeedPolicyCommitted(configHash, policy.basketEth, policy.lpNativeBudget);
    }

    function configureSystem() external {
        _onlySetupAuthority();
        if (!seedConfigCommitted) revert InvalidSeedConfig();
        if (systemConfigured) revert SystemAlreadyConfigured();
        LiquiditySeedValidation.validateConfiguredGraph(_graphConfig(), false);
        systemConfigured = true;
        delete setupAuthority;
        emit SystemConfigured(genesisEscrow, vault, zap);
    }

    function fund() external payable nonReentrant {
        if (msg.sender != founder) revert OnlyFounder();
        _requireRuntimeGraph();
        if (ISeedGenesis(genesisEscrow).state() != 0) revert WrongGenesisState();
        if (msg.value == 0) revert InvalidFunding();
        uint256 total = prefundedETH + msg.value;
        if (total > requiredFounderNotional) revert InvalidFunding();
        prefundedETH = total;
        emit FounderSeedFunded(msg.value, total);
    }

    function unfundFounderSeed(address receiver) external nonReentrant returns (uint256 amount) {
        if (msg.sender != founder) revert OnlyFounder();
        if (receiver != founder) revert InvalidReceiver();
        if (!systemConfigured) revert SystemNotConfigured();
        _requireCodehash(genesisEscrow, genesisEscrowCodehash);
        if (ISeedGenesis(genesisEscrow).state() != 0) revert WrongGenesisState();
        amount = prefundedETH;
        if (amount == 0) revert InvalidFunding();
        prefundedETH = 0;
        _sendFounder(amount);
        emit FounderSeedUnfunded(amount);
    }

    function seedAndLockAndFinalize() external nonReentrant returns (uint256 tokenId) {
        if (seeded) revert AlreadySeeded();
        _requireRuntimeGraph();
        ISeedGenesis genesis = ISeedGenesis(genesisEscrow);
        if (genesis.state() != 4 || block.timestamp >= genesis.launchDeadline()) revert WrongGenesisState();
        if (genesis.activeFounderNotional() != requiredFounderNotional) revert InvalidFunding();
        if (prefundedETH != requiredFounderNotional || !ISeedVault(vault).bootstrapped()) revert InvalidFunding();
        uint256 genesisBudget = genesis.basketBudget();
        if (genesisBudget == 0 || genesisBudget % 5 != 0 || genesis.totalExecutedETH() != genesisBudget) {
            revert InvalidSeedConfig();
        }

        SeedSnapshot memory snapshot = _snapshotSeedBalances();
        uint256[5] memory minimums = _deriveMinimums(snapshot.basketAssets, genesisBudget);
        seeded = true;
        uint256[5] memory acquired = _executeSeedBuys(snapshot, minimums);
        (uint256 seedShares, uint256[5] memory deposited) = _mintSeedShares(snapshot, acquired);
        LiquiditySeedValidation.ExecutionResult memory execution = LiquiditySeedValidation.deriveExecution(
            _executionInputs(snapshot.basketAssets, acquired, deposited, seedShares)
        );
        _storeExecution(execution);

        PoolKey memory key = _canonicalKey();
        int24 initializedTick = poolManager.initialize(key, execution.sqrtPriceX96);
        if (initializedTick != execution.initialTick) revert InvalidPosition();
        tokenId = _mintPosition(key, snapshot.positionManagerEthBalance);

        if (IERC20(metf).balanceOf(address(this)) != snapshot.metfBalance + seedShares - execution.lpMetf) {
            revert BalanceIntegrity();
        }
        uint256 surplus = seedShares - execution.lpMetf;
        if (surplus != 0) IERC20(metf).safeTransfer(address(lock), surplus);
        if (
            IERC20(metf).balanceOf(address(this)) != snapshot.metfBalance
                || IERC20(metf).balanceOf(address(lock)) != snapshot.lockMetfBalance + surplus
        ) revert BalanceIntegrity();

        IERC721(address(positionManager)).safeTransferFrom(address(this), address(lock), tokenId);
        if (IERC721(address(positionManager)).ownerOf(tokenId) != address(lock) || lock.lockedTokenId() != tokenId) {
            revert InvalidPosition();
        }
        positionTokenId = tokenId;

        uint256 spent = basketEth + execution.lpNative;
        if (snapshot.ethBalance < spent || address(this).balance != snapshot.ethBalance - spent) {
            revert BalanceIntegrity();
        }
        prefundedETH = lpNativeBudget - execution.lpNative;

        genesis.finalizeLiquidity(tokenId);
        if (genesis.state() != 5) revert WrongGenesisState();
        emit LiquiditySeeded(
            tokenId,
            seedShares,
            execution.sqrtPriceX96,
            execution.liquidity,
            execution.lpNative,
            execution.lpMetf,
            prefundedETH
        );
    }

    /// @notice Recovers only tracked, unspent Founder capital after a failed launch.
    function recoverFounderSeed(address receiver) external nonReentrant returns (uint256 amount) {
        if (msg.sender != founder) revert OnlyFounder();
        if (receiver != founder) revert InvalidReceiver();
        if (!systemConfigured) revert SystemNotConfigured();
        _requireCodehash(genesisEscrow, genesisEscrowCodehash);
        uint8 genesisState = ISeedGenesis(genesisEscrow).state();
        if (genesisState != 6 && genesisState != 7) revert WrongGenesisState();
        amount = prefundedETH;
        if (amount == 0) revert InvalidFunding();
        prefundedETH = 0;
        _sendFounder(amount);
        emit FounderSeedRecovered(amount);
    }

    function lastMinTokenOut() external view returns (uint256[5] memory) {
        return _lastMinTokenOut;
    }

    function lastAcquired() external view returns (uint256[5] memory) {
        return _lastAcquired;
    }

    function lastDeposited() external view returns (uint256[5] memory) {
        return _lastDeposited;
    }

    function previewSeedConfigHash(SystemConfig calldata system, SeedPolicy calldata policy)
        external
        view
        returns (bytes32)
    {
        uint256 founderNotional = LiquiditySeedValidation.validatePolicy(policy.basketEth, policy.lpNativeBudget);
        return _seedConfigHash(system, policy, founderNotional);
    }

    function _deriveMinimums(address[5] memory assets, uint256 genesisBudget)
        internal
        view
        returns (uint256[5] memory minimums)
    {
        uint256 seedLegEth = basketEth / 5;
        uint256 genesisLegEth = genesisBudget / 5;
        for (uint256 i; i < 5; ++i) {
            minimums[i] = LiquiditySeedValidation.minimumSeedOutput(
                ISeedVault(vault).bootstrapReceived(assets[i]), seedLegEth, genesisLegEth
            );
        }
    }

    function _executeSeedBuys(SeedSnapshot memory snapshot, uint256[5] memory minimums)
        internal
        returns (uint256[5] memory acquired)
    {
        acquired = ISeedZap(zap).executeSeedBasket{value: basketEth}(minimums);
        for (uint256 i; i < 5; ++i) {
            if (
                acquired[i] == 0
                    || IERC20(snapshot.basketAssets[i]).balanceOf(address(this))
                        != snapshot.basketBalances[i] + acquired[i]
            ) revert BalanceIntegrity();
            _lastMinTokenOut[i] = minimums[i];
            _lastAcquired[i] = acquired[i];
        }
    }

    function _mintSeedShares(SeedSnapshot memory snapshot, uint256[5] memory acquired)
        internal
        returns (uint256 seedShares, uint256[5] memory deposited)
    {
        for (uint256 i; i < 5; ++i) {
            IERC20(snapshot.basketAssets[i]).forceApprove(vault, acquired[i]);
        }
        uint256[5] memory proportionalAmounts;
        (seedShares, deposited, proportionalAmounts) = ISeedVault(vault).seedMint(acquired, address(this));
        proportionalAmounts;
        uint256 metfAfter = IERC20(metf).balanceOf(address(this));
        if (seedShares == 0 || metfAfter < snapshot.metfBalance || metfAfter - snapshot.metfBalance != seedShares) {
            revert BalanceIntegrity();
        }
        for (uint256 i; i < 5; ++i) {
            IERC20 token = IERC20(snapshot.basketAssets[i]);
            token.forceApprove(vault, 0);
            if (
                deposited[i] == 0 || deposited[i] > acquired[i]
                    || token.balanceOf(address(this)) != snapshot.basketBalances[i]
                    || token.allowance(address(this), vault) != 0
            ) revert BalanceIntegrity();
            _lastDeposited[i] = deposited[i];
        }
    }

    function _executionInputs(
        address[5] memory assets,
        uint256[5] memory acquired,
        uint256[5] memory deposited,
        uint256 seedShares
    ) internal view returns (LiquiditySeedValidation.ExecutionInputs memory inputs) {
        inputs.seedLegEth = basketEth / 5;
        inputs.lpNativeBudget = lpNativeBudget;
        inputs.seedShares = seedShares;
        inputs.metfSupply = IERC20(metf).totalSupply();
        inputs.acquired = acquired;
        inputs.deposited = deposited;
        for (uint256 i; i < 5; ++i) {
            inputs.liveVaultBalances[i] = IERC20(assets[i]).balanceOf(vault);
            inputs.bootstrapReceived[i] = ISeedVault(vault).bootstrapReceived(assets[i]);
            inputs.deferredUnits[i] = ISeedVault(vault).totalDeferredUnits(assets[i]);
        }
    }

    function _storeExecution(LiquiditySeedValidation.ExecutionResult memory execution) internal {
        conservativeNavX128 = execution.conservativeNavX128;
        sqrtPriceX96 = execution.sqrtPriceX96;
        initialTick = execution.initialTick;
        liquidity = execution.liquidity;
        lpNative = execution.lpNative;
        lpMetf = execution.lpMetf;
    }

    function _snapshotSeedBalances() internal view returns (SeedSnapshot memory snapshot) {
        snapshot.ethBalance = address(this).balance;
        snapshot.metfBalance = IERC20(metf).balanceOf(address(this));
        snapshot.lockMetfBalance = IERC20(metf).balanceOf(address(lock));
        snapshot.positionManagerEthBalance = address(positionManager).balance;
        snapshot.basketAssets = ISeedVault(vault).basket();
        for (uint256 i; i < 5; ++i) {
            snapshot.basketBalances[i] = IERC20(snapshot.basketAssets[i]).balanceOf(address(this));
        }
    }

    function _mintPosition(PoolKey memory key, uint256 positionManagerEthBefore) internal returns (uint256 tokenId) {
        IERC20(metf).forceApprove(address(permit2), lpMetf);
        permit2.approve(metf, address(positionManager), uint160(lpMetf), 0);
        tokenId = positionManager.nextTokenId();

        bytes memory actions = abi.encodePacked(uint8(Actions.MINT_POSITION), uint8(Actions.SETTLE_PAIR));
        bytes[] memory params = new bytes[](2);
        params[0] = abi.encode(
            key,
            TICK_LOWER,
            TICK_UPPER,
            uint256(liquidity),
            uint128(lpNative),
            uint128(lpMetf),
            address(this),
            bytes("")
        );
        params[1] = abi.encode(key.currency0, key.currency1);
        positionManager.modifyLiquidities{value: lpNative}(abi.encode(actions, params), block.timestamp);

        permit2.approve(metf, address(positionManager), 0, 0);
        IERC20(metf).forceApprove(address(permit2), 0);
        (uint160 remainingPermit,,) = permit2.allowance(address(this), metf, address(positionManager));
        if (remainingPermit != 0 || IERC20(metf).allowance(address(this), address(permit2)) != 0) {
            revert AllowanceNotCleared();
        }
        if (address(positionManager).balance != positionManagerEthBefore) revert BalanceIntegrity();
        if (positionManager.nextTokenId() != tokenId + 1) revert InvalidPosition();
        if (IERC721(address(positionManager)).ownerOf(tokenId) != address(this)) revert InvalidPosition();
        if (positionManager.getPositionLiquidity(tokenId) != liquidity) revert InvalidPosition();
        (PoolKey memory storedKey, PositionInfo info) = positionManager.getPoolAndPositionInfo(tokenId);
        if (
            keccak256(abi.encode(storedKey)) != keccak256(abi.encode(key)) || info.tickLower() != TICK_LOWER
                || info.tickUpper() != TICK_UPPER
        ) revert InvalidPosition();
    }

    function _seedConfigHash(SystemConfig calldata system, SeedPolicy calldata policy, uint256 founderNotional)
        internal
        view
        returns (bytes32)
    {
        bytes32 policyHash = keccak256(
            abi.encode(
                SEED_POLICY_TYPEHASH,
                policy.basketEth,
                policy.lpNativeBudget,
                founderNotional,
                MAX_SEED_SLIPPAGE_BPS,
                VALUATION_HAIRCUT_BPS,
                LP_FEE,
                TICK_SPACING,
                TICK_LOWER,
                TICK_UPPER
            )
        );
        return keccak256(abi.encode(SEED_CONFIG_TYPEHASH, _systemHash(system), policyHash));
    }

    function _systemHash(SystemConfig calldata system) internal view returns (bytes32) {
        bytes32 codehashesHash = keccak256(
            abi.encode(
                SEED_CODEHASHES_TYPEHASH,
                address(this).codehash,
                system.genesisEscrowCodehash,
                system.vaultCodehash,
                system.metfCodehash,
                system.zapCodehash,
                system.feeHookCodehash,
                positionManagerCodehash,
                poolManagerCodehash,
                permit2Codehash,
                liquidityLockCodehash
            )
        );
        PoolKey memory key = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(system.metf),
            fee: LP_FEE,
            tickSpacing: TICK_SPACING,
            hooks: IHooks(system.feeHook)
        });
        bytes32 poolKeyHash = keccak256(
            abi.encode(
                SEED_POOL_KEY_TYPEHASH,
                Currency.unwrap(key.currency0),
                Currency.unwrap(key.currency1),
                key.fee,
                key.tickSpacing,
                address(key.hooks),
                PoolId.unwrap(key.toId())
            )
        );
        bytes32[16] memory fields;
        fields[0] = SEED_SYSTEM_TYPEHASH;
        fields[1] = bytes32(block.chainid);
        fields[2] = bytes32(uint256(uint160(address(this))));
        fields[3] = bytes32(uint256(uint160(founder)));
        fields[4] = bytes32(uint256(uint160(system.genesisEscrow)));
        fields[5] = bytes32(uint256(uint160(system.vault)));
        fields[6] = bytes32(uint256(uint160(system.metf)));
        fields[7] = bytes32(uint256(uint160(system.zap)));
        fields[8] = bytes32(uint256(uint160(system.feeHook)));
        fields[9] = bytes32(uint256(uint160(address(positionManager))));
        fields[10] = bytes32(uint256(uint160(address(poolManager))));
        fields[11] = bytes32(uint256(uint160(address(permit2))));
        fields[12] = bytes32(uint256(uint160(address(lock))));
        fields[13] = system.routesHash;
        fields[14] = poolKeyHash;
        fields[15] = codehashesHash;
        bytes32 systemHash;
        assembly ("memory-safe") {
            systemHash := keccak256(fields, 0x200)
        }
        return systemHash;
    }

    function _requireRuntimeGraph() internal view {
        if (!systemConfigured) revert SystemNotConfigured();
        LiquiditySeedValidation.validateConfiguredGraph(_graphConfig(), true);
    }

    function _storeSystem(SystemConfig calldata system) internal {
        genesisEscrow = system.genesisEscrow;
        vault = system.vault;
        metf = system.metf;
        zap = system.zap;
        feeHook = system.feeHook;
        genesisEscrowCodehash = system.genesisEscrowCodehash;
        vaultCodehash = system.vaultCodehash;
        metfCodehash = system.metfCodehash;
        zapCodehash = system.zapCodehash;
        feeHookCodehash = system.feeHookCodehash;
        routesHash = system.routesHash;
    }

    function _graphConfig() internal view returns (LiquiditySeedValidation.GraphConfig memory graph) {
        graph.seed = address(this);
        graph.founder = founder;
        graph.genesis = genesisEscrow;
        graph.vault = vault;
        graph.metf = metf;
        graph.zap = zap;
        graph.hook = feeHook;
        graph.positionManager = address(positionManager);
        graph.poolManager = address(poolManager);
        graph.permit2 = address(permit2);
        graph.lock = address(lock);
        graph.genesisCodehash = genesisEscrowCodehash;
        graph.vaultCodehash = vaultCodehash;
        graph.metfCodehash = metfCodehash;
        graph.zapCodehash = zapCodehash;
        graph.hookCodehash = feeHookCodehash;
        graph.positionManagerCodehash = positionManagerCodehash;
        graph.poolManagerCodehash = poolManagerCodehash;
        graph.permit2Codehash = permit2Codehash;
        graph.lockCodehash = liquidityLockCodehash;
        graph.routesHash = routesHash;
        graph.seedConfigHash = seedConfigHash;
        graph.requiredFounderNotional = requiredFounderNotional;
    }

    function _canonicalKey() internal view returns (PoolKey memory key) {
        key = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(metf),
            fee: LP_FEE,
            tickSpacing: TICK_SPACING,
            hooks: IHooks(feeHook)
        });
    }

    function _requireCodehash(address target, bytes32 expected) internal view {
        if (
            target == address(0) || expected == bytes32(0) || expected == EMPTY_CODEHASH || target.code.length == 0
                || target.codehash != expected
        ) revert CodehashChanged();
    }

    function _sendFounder(uint256 amount) internal {
        (bool sent,) = payable(founder).call{value: amount}("");
        if (!sent) revert TransferFailed();
    }

    function _onlySetupAuthority() internal view {
        if (msg.sender != setupAuthority || setupAuthority == address(0)) revert OnlySetupAuthority();
    }
}
