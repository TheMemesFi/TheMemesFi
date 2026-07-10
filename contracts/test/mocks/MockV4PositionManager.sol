// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ERC721} from "@openzeppelin/contracts/token/ERC721/ERC721.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {PositionInfo, PositionInfoLibrary} from "@uniswap/v4-periphery/src/libraries/PositionInfoLibrary.sol";
import {Actions} from "@uniswap/v4-periphery/src/libraries/Actions.sol";

contract MockSeedPermit2 {
    struct PackedAllowance {
        uint160 amount;
        uint48 expiration;
        uint48 nonce;
    }

    mapping(address owner => mapping(address token => mapping(address spender => PackedAllowance))) private _allowance;

    function approve(address token, address spender, uint160 amount, uint48 expiration) external {
        _allowance[msg.sender][token][spender].amount = amount;
        _allowance[msg.sender][token][spender].expiration = expiration == 0 ? uint48(block.timestamp) : expiration;
    }

    function allowance(address owner, address token, address spender)
        external
        view
        returns (uint160 amount, uint48 expiration, uint48 nonce)
    {
        PackedAllowance memory allowed = _allowance[owner][token][spender];
        return (allowed.amount, allowed.expiration, allowed.nonce);
    }

    function transferFrom(address from, address to, uint160 amount, address token) external {
        PackedAllowance storage allowed = _allowance[from][token][msg.sender];
        require(block.timestamp <= allowed.expiration, "permit expired");
        require(allowed.amount >= amount, "permit allowance");
        allowed.amount -= amount;
        require(IERC20(token).transferFrom(from, to, amount), "token pull");
    }
}

contract MockSeedPoolManager {
    bool public initialized;
    bool public failInitialize;
    address public initializeSender;
    uint160 public initializedSqrtPriceX96;
    PoolKey private _key;

    function setFailInitialize(bool status) external {
        failInitialize = status;
    }

    function initialize(PoolKey calldata key, uint160 sqrtPriceX96) external returns (int24 tick) {
        require(!failInitialize, "initialize failed");
        require(!initialized, "already initialized");
        bytes4 response = key.hooks.beforeInitialize(msg.sender, key, sqrtPriceX96);
        require(response == IHooks.beforeInitialize.selector, "hook response");
        initialized = true;
        initializeSender = msg.sender;
        initializedSqrtPriceX96 = sqrtPriceX96;
        _key = key;
        tick = TickMath.getTickAtSqrtPrice(sqrtPriceX96);
    }

    function initializedKey() external view returns (PoolKey memory) {
        return _key;
    }

    receive() external payable {}
}

contract MockV4PositionManager is ERC721 {
    MockSeedPoolManager public immutable poolManager;
    MockSeedPermit2 public immutable permit2;
    uint256 public nextTokenId = 1;
    bool public failModify;
    bool public corruptPosition;
    bytes public lastActions;

    mapping(uint256 tokenId => uint128 liquidity) private _liquidity;
    mapping(uint256 tokenId => PositionInfo info) private _positionInfo;
    mapping(bytes25 id => PoolKey key) private _poolKeys;

    constructor(MockSeedPoolManager poolManager_, MockSeedPermit2 permit2_) ERC721("Mock v4 Position", "MOCK-V4-POS") {
        poolManager = poolManager_;
        permit2 = permit2_;
    }

    function setFailModify(bool status) external {
        failModify = status;
    }

    function setCorruptPosition(bool status) external {
        corruptPosition = status;
    }

    function modifyLiquidities(bytes calldata unlockData, uint256 deadline) external payable {
        require(!failModify, "modify failed");
        require(block.timestamp <= deadline, "deadline");
        (bytes memory actions, bytes[] memory params) = abi.decode(unlockData, (bytes, bytes[]));
        require(actions.length == 2 && params.length == 2, "action length");
        require(uint8(actions[0]) == Actions.MINT_POSITION, "mint action");
        require(uint8(actions[1]) == Actions.SETTLE_PAIR, "settle action");
        lastActions = actions;

        (
            PoolKey memory key,
            int24 tickLower,
            int24 tickUpper,
            uint256 liquidity,
            uint128 amount0Max,
            uint128 amount1Max,
            address owner,
            bytes memory hookData
        ) = abi.decode(params[0], (PoolKey, int24, int24, uint256, uint128, uint128, address, bytes));
        hookData;
        (Currency settle0, Currency settle1) = abi.decode(params[1], (Currency, Currency));
        require(settle0 == key.currency0 && settle1 == key.currency1, "settle pair");
        require(msg.value == amount0Max, "native debt");

        permit2.transferFrom(msg.sender, address(poolManager), amount1Max, Currency.unwrap(key.currency1));
        (bool sent,) = address(poolManager).call{value: msg.value}("");
        require(sent, "native settle");

        uint256 tokenId = nextTokenId++;
        _mint(owner, tokenId);
        PositionInfo info =
            PositionInfoLibrary.initialize(key, corruptPosition ? tickLower + key.tickSpacing : tickLower, tickUpper);
        _positionInfo[tokenId] = info;
        _poolKeys[info.poolId()] = key;
        _liquidity[tokenId] = uint128(liquidity);
    }

    function getPositionLiquidity(uint256 tokenId) external view returns (uint128) {
        return _liquidity[tokenId];
    }

    function getPoolAndPositionInfo(uint256 tokenId) external view returns (PoolKey memory, PositionInfo) {
        PositionInfo info = _positionInfo[tokenId];
        return (_poolKeys[info.poolId()], info);
    }

    receive() external payable {}
}

contract MockSeedVault {
    using Math for uint256;

    bool public configured;
    bool public bootstrapped;
    bool public seedMinted;
    address public metf;
    address public genesisEscrow;
    address public liquidityLock;
    address public positionManager;
    address public liquiditySeedEscrow;
    address[5] private _basket;
    mapping(address token => uint256 amount) public bootstrapReceived;
    mapping(address token => uint256 units) public totalDeferredUnits;

    constructor(address[5] memory basket_) {
        _basket = basket_;
    }

    function configure(address metf_, address genesis_, address lock_, address positionManager_, address seed_)
        external
    {
        metf = metf_;
        genesisEscrow = genesis_;
        liquidityLock = lock_;
        positionManager = positionManager_;
        liquiditySeedEscrow = seed_;
        configured = true;
    }

    function basket() external view returns (address[5] memory) {
        return _basket;
    }

    function initializeBootstrap(uint256[5] calldata amounts, uint256 supply, address receiver) external {
        require(configured && !bootstrapped, "bootstrap state");
        require(supply != 0 && receiver != address(0), "bootstrap args");
        for (uint256 i; i < 5; ++i) {
            require(amounts[i] != 0, "bootstrap amount");
            MockSeedBasketToken(_basket[i]).mint(address(this), amounts[i]);
            bootstrapReceived[_basket[i]] = amounts[i];
        }
        bootstrapped = true;
        MockSeedMETF(metf).mint(receiver, supply);
    }

    function setDeferredUnits(uint256[5] calldata units) external {
        for (uint256 i; i < 5; ++i) {
            totalDeferredUnits[_basket[i]] = units[i];
        }
    }

    function seedMint(uint256[5] calldata maxAmounts, address receiver)
        external
        returns (uint256 shares, uint256[5] memory received, uint256[5] memory proportionalAmounts)
    {
        require(bootstrapped && !seedMinted, "seed state");
        require(msg.sender == liquiditySeedEscrow && receiver == liquiditySeedEscrow, "seed only");
        require(MockSeedGenesis(genesisEscrow).state() == 4, "genesis state");

        uint256 supply = IERC20(metf).totalSupply();
        uint256[5] memory pricingBalances;
        uint256[5] memory effectiveSupply;
        shares = type(uint256).max;
        seedMinted = true;
        for (uint256 i; i < 5; ++i) {
            address token = _basket[i];
            uint256 liveBalance = IERC20(token).balanceOf(address(this));
            pricingBalances[i] = Math.min(liveBalance, bootstrapReceived[token]);
            effectiveSupply[i] = supply + totalDeferredUnits[token];
            require(maxAmounts[i] != 0, "zero seed");
            require(IERC20(token).transferFrom(msg.sender, address(this), maxAmounts[i]), "seed pull");
            received[i] = maxAmounts[i];
            uint256 candidate = Math.mulDiv(received[i], effectiveSupply[i] + 1, pricingBalances[i] + 1);
            shares = Math.min(shares, candidate);
        }
        require(shares != 0 && shares != type(uint256).max, "zero shares");
        for (uint256 i; i < 5; ++i) {
            proportionalAmounts[i] =
                Math.mulDiv(shares, pricingBalances[i] + 1, effectiveSupply[i] + 1, Math.Rounding.Ceil);
        }
        MockSeedMETF(metf).mint(receiver, shares);
    }

    function mintMetf(address receiver, uint256 amount) external {
        MockSeedMETF(metf).mint(receiver, amount);
    }
}

contract MockSeedMETF is ERC20 {
    address public immutable vault;

    constructor(address vault_) ERC20("Meme ETF", "mETF") {
        vault = vault_;
    }

    function mint(address receiver, uint256 amount) external {
        require(msg.sender == vault, "only vault");
        _mint(receiver, amount);
    }
}

contract MockSeedGenesis {
    address public immutable founder;
    uint8 public state;
    address public vault;
    address public metf;
    address public zap;
    address public liquiditySeedEscrow;
    address public liquidityLock;
    address public positionManager;
    bytes32 public expectedSeedConfigHash;
    uint256 public requiredFounderNotional;
    uint256 public activeFounderNotional;
    uint256 public basketBudget;
    uint256 public totalExecutedETH;
    uint64 public launchDeadline;
    uint256 public finalizedTokenId;
    bool public failFinalize;

    constructor(address founder_) {
        founder = founder_;
    }

    function configure(
        address vault_,
        address metf_,
        address zap_,
        address seed_,
        address lock_,
        address positionManager_,
        bytes32 seedHash_,
        uint256 founderNotional_
    ) external {
        vault = vault_;
        metf = metf_;
        zap = zap_;
        liquiditySeedEscrow = seed_;
        liquidityLock = lock_;
        positionManager = positionManager_;
        expectedSeedConfigHash = seedHash_;
        requiredFounderNotional = founderNotional_;
    }

    function setState(uint8 state_) external {
        state = state_;
    }

    function setActiveFounderNotional(uint256 amount) external {
        activeFounderNotional = amount;
    }

    function setGenesisOutcome(uint256 basketBudget_) external {
        basketBudget = basketBudget_;
        totalExecutedETH = basketBudget_;
    }

    function setLaunchDeadline(uint64 deadline) external {
        launchDeadline = deadline;
    }

    function setFailFinalize(bool status) external {
        failFinalize = status;
    }

    function finalizeLiquidity(uint256 tokenId) external {
        require(!failFinalize, "finalize failed");
        require(msg.sender == liquiditySeedEscrow, "only seed");
        require(state == 4 && block.timestamp < launchDeadline, "state");
        require(MockV4PositionManager(payable(positionManager)).ownerOf(tokenId) == liquidityLock, "owner");
        finalizedTokenId = tokenId;
        state = 5;
    }
}

contract MockSeedHook {
    address public immutable initializer;
    address public immutable poolManager;
    address public immutable metfCurrency;
    bytes32 public canonicalPoolId;

    constructor(address initializer_, address poolManager_, address metf_) {
        initializer = initializer_;
        poolManager = poolManager_;
        metfCurrency = metf_;
    }

    function setCanonicalPoolId(bytes32 poolId_) external {
        require(canonicalPoolId == bytes32(0), "already set");
        canonicalPoolId = poolId_;
    }

    function LP_FEE() external pure returns (uint24) {
        return 3_000;
    }

    function TICK_SPACING() external pure returns (int24) {
        return 60;
    }

    function beforeInitialize(address sender, PoolKey calldata, uint160) external view returns (bytes4) {
        require(msg.sender == poolManager, "only manager");
        require(sender == initializer, "only initializer");
        return IHooks.beforeInitialize.selector;
    }
}

contract MockSeedZap {
    address public immutable vault;
    address public immutable metf;
    address public immutable genesisEscrow;
    address public immutable liquiditySeedEscrow;
    bytes32 public immutable computedRoutesHash;
    bytes32 public routeHash;
    bool public routesFinalized;
    bool public failSeedBasket;
    uint256[5] private _tokensPerEth;

    constructor(address vault_, address metf_, address genesis_, address seed_, bytes32 routesHash_) {
        vault = vault_;
        metf = metf_;
        genesisEscrow = genesis_;
        liquiditySeedEscrow = seed_;
        computedRoutesHash = routesHash_;
        for (uint256 i; i < 5; ++i) {
            _tokensPerEth[i] = 1_000e18;
        }
    }

    function finalizeRoutes() external {
        routesFinalized = true;
        routeHash = computedRoutesHash;
    }

    function computeRouteHash() external view returns (bytes32) {
        return computedRoutesHash;
    }

    function setFailSeedBasket(bool status) external {
        failSeedBasket = status;
    }

    function setTokensPerEth(uint256[5] calldata tokensPerEth_) external {
        _tokensPerEth = tokensPerEth_;
    }

    function executeSeedBasket(uint256[5] calldata minTokenOut) external payable returns (uint256[5] memory received) {
        require(!failSeedBasket, "seed basket failed");
        require(msg.sender == liquiditySeedEscrow, "seed only");
        require(msg.value != 0 && msg.value % 5 == 0, "split");
        uint256 ethPerLeg = msg.value / 5;
        address[5] memory assets = MockSeedVault(vault).basket();
        for (uint256 i; i < 5; ++i) {
            received[i] = Math.mulDiv(ethPerLeg, _tokensPerEth[i], 1 ether);
            require(received[i] >= minTokenOut[i] && received[i] != 0, "slippage");
            MockSeedBasketToken(assets[i]).mint(msg.sender, received[i]);
        }
    }
}

contract MockSeedBasketToken is ERC20 {
    constructor(string memory name_) ERC20(name_, name_) {}

    function mint(address receiver, uint256 amount) external {
        _mint(receiver, amount);
    }

    function burn(address owner, uint256 amount) external {
        _burn(owner, amount);
    }
}

contract ForceSeedEther {
    constructor() payable {}

    function force(address payable receiver) external {
        selfdestruct(receiver);
    }
}
