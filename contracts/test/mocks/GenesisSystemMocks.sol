// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {METF} from "../../src/METF.sol";

interface IGenesisRefundUsage {
    function refundUnitsUsed(address user, uint256 asset) external view returns (uint256);
}

interface IGenesisFinalizeCallback {
    function finalizeLiquidity(uint256 tokenId) external;
}

contract GenesisTokenMock is ERC20 {
    uint256 public maxTransfer;
    uint16 public transferFeeBps;
    uint16 public senderSurchargeBps;
    address public callbackTarget;
    bytes public callbackData;
    address public guardedGenesis;
    address public guardedUser;
    uint256 public guardedAsset;
    uint256 public failBalanceQueryAtUnits;

    constructor(string memory name_, string memory symbol_) ERC20(name_, symbol_) {}

    function mint(address receiver, uint256 amount) external {
        _mint(receiver, amount);
    }

    function burn(address holder, uint256 amount) external {
        _burn(holder, amount);
    }

    function setMaxTransfer(uint256 amount) external {
        maxTransfer = amount;
    }

    function setTransferFeeBps(uint16 bps) external {
        require(bps <= 10_000, "BPS");
        transferFeeBps = bps;
    }

    function setSenderSurchargeBps(uint16 bps) external {
        senderSurchargeBps = bps;
    }

    function setCallback(address target, bytes calldata data) external {
        callbackTarget = target;
        callbackData = data;
    }

    function clearCallback() external {
        callbackTarget = address(0);
        delete callbackData;
    }

    function setRefundStateBalanceGuard(address genesis, address user, uint256 asset, uint256 units) external {
        guardedGenesis = genesis;
        guardedUser = user;
        guardedAsset = asset;
        failBalanceQueryAtUnits = units;
    }

    function clearRefundStateBalanceGuard() external {
        guardedGenesis = address(0);
        guardedUser = address(0);
        guardedAsset = 0;
        failBalanceQueryAtUnits = 0;
    }

    function balanceOf(address account) public view override returns (uint256) {
        if (
            failBalanceQueryAtUnits != 0 && account == guardedGenesis
                && IGenesisRefundUsage(guardedGenesis).refundUnitsUsed(guardedUser, guardedAsset)
                    >= failBalanceQueryAtUnits
        ) revert("REFUND_STATE_BALANCE_GUARD");
        return super.balanceOf(account);
    }

    function _update(address from, address to, uint256 amount) internal override {
        if (from != address(0) && to != address(0)) {
            if (maxTransfer != 0) require(amount <= maxTransfer, "TRANSFER_CAP");
            uint256 surcharge = (amount * senderSurchargeBps) / 10_000;
            uint256 fee = (amount * transferFeeBps) / 10_000;
            if (fee != 0) {
                super._update(from, address(0), fee);
                amount -= fee;
            }
            if (surcharge != 0) super._update(from, address(0), surcharge);
            super._update(from, to, amount);
            if (callbackTarget != address(0)) {
                (bool ok,) = callbackTarget.call(callbackData);
                require(ok, "CALLBACK");
            }
            return;
        }
        super._update(from, to, amount);
    }
}

contract GenesisMetfMock is ERC20 {
    address public immutable vault;

    constructor(address vault_) ERC20("Meme ETF", "mETF") {
        vault = vault_;
    }

    function mint(address receiver, uint256 amount) external {
        require(msg.sender == vault, "ONLY_VAULT");
        _mint(receiver, amount);
    }
}

contract GenesisVaultMock {
    uint256 public constant GENESIS_TOTAL_SUPPLY = 1_000_000_000e18;
    uint256 public constant LOCKED_BOOTSTRAP_SHARES = 1_000_000;

    address[5] private _basket;
    address public metf;
    address public genesisEscrow;
    address public liquidityLock;
    address public positionManager;
    address public liquiditySeedEscrow;
    bytes32 public systemCommitment;
    bool public configured;
    bool public bootstrapped;
    bool public failBootstrap;

    constructor(address[5] memory basket_) {
        _basket = basket_;
    }

    function basket() external view returns (address[5] memory) {
        return _basket;
    }

    function setSystem(
        address metf_,
        address genesis_,
        address lock_,
        address positionManager_,
        address seed_,
        bytes32 commitment_
    ) external {
        metf = metf_;
        genesisEscrow = genesis_;
        liquidityLock = lock_;
        positionManager = positionManager_;
        liquiditySeedEscrow = seed_;
        systemCommitment = commitment_;
        configured = true;
    }

    function setSystemCommitment(bytes32 commitment_) external {
        systemCommitment = commitment_;
    }

    function setFailBootstrap(bool status) external {
        failBootstrap = status;
    }

    function bootstrap(uint256[5] calldata maxAmounts) external returns (uint256[5] memory received) {
        require(msg.sender == genesisEscrow, "ONLY_GENESIS");
        require(!failBootstrap, "BOOTSTRAP_FAIL");
        require(!bootstrapped, "BOOTSTRAPPED");
        bootstrapped = true;
        for (uint256 i; i < 5; ++i) {
            uint256 beforeBalance = IERC20(_basket[i]).balanceOf(address(this));
            IERC20(_basket[i]).transferFrom(msg.sender, address(this), maxAmounts[i]);
            received[i] = IERC20(_basket[i]).balanceOf(address(this)) - beforeBalance;
        }
        GenesisMetfMock(metf).mint(liquidityLock, LOCKED_BOOTSTRAP_SHARES);
        GenesisMetfMock(metf).mint(genesisEscrow, GENESIS_TOTAL_SUPPLY - LOCKED_BOOTSTRAP_SHARES);
    }
}

contract GenesisV3PoolMock {
    address public immutable token0;
    address public immutable token1;
    address public immutable factory;
    uint24 public immutable fee = 3_000;
    bool public failObserve;
    bool public enforceWindow;
    uint32 public expectedOlder;
    uint32 public expectedEnd;

    constructor(address token0_, address token1_, address factory_) {
        token0 = token0_;
        token1 = token1_;
        factory = factory_;
    }

    function setFailObserve(bool status) external {
        failObserve = status;
    }

    function setExpectedWindow(uint32 older, uint32 end) external {
        enforceWindow = true;
        expectedOlder = older;
        expectedEnd = end;
    }

    function observe(uint32[] calldata secondsAgos)
        external
        view
        returns (int56[] memory ticks, uint160[] memory secondsPerLiquidity)
    {
        require(!failObserve, "OBSERVE_FAIL");
        require(secondsAgos.length == 2, "WINDOW");
        if (enforceWindow) {
            require(secondsAgos[0] == expectedOlder && secondsAgos[1] == expectedEnd, "PIN");
        }
        ticks = new int56[](2);
        secondsPerLiquidity = new uint160[](2);
        // Tick zero means one token unit per WETH unit.
        ticks[0] = 0;
        ticks[1] = 0;
    }
}

contract GenesisV2PoolMock {
    address public immutable token0;
    address public immutable token1;
    address public immutable factory;
    uint256 public price0CumulativeLast;
    uint256 public price1CumulativeLast;
    uint112 public reserve0 = 1 ether;
    uint112 public reserve1 = 1 ether;
    uint32 public blockTimestampLast;

    constructor(address token0_, address token1_, address factory_) {
        token0 = token0_;
        token1 = token1_;
        factory = factory_;
        blockTimestampLast = uint32(block.timestamp);
    }

    function syncCumulative() external {
        uint32 now32 = uint32(block.timestamp);
        uint32 elapsed;
        unchecked {
            elapsed = now32 - blockTimestampLast;
        }
        price0CumulativeLast += (uint256(1) << 112) * elapsed;
        price1CumulativeLast += (uint256(1) << 112) * elapsed;
        blockTimestampLast = now32;
    }

    function getReserves() external view returns (uint112, uint112, uint32) {
        return (reserve0, reserve1, blockTimestampLast);
    }
}

contract GenesisZapMock {
    enum Venue {
        None,
        V2,
        V3
    }

    struct Route {
        Venue venue;
        address pool;
        uint24 fee;
        bytes32 poolCodehash;
    }

    address public immutable vault;
    address public immutable metf;
    address public immutable feeCollector;
    address public immutable weth;
    address public immutable genesisEscrow;
    address public immutable liquiditySeedEscrow;
    Route[5] private _routes;
    bytes32 public immutable expectedRouteHash;
    bytes32 public routeHash;
    bool public routesFinalized;
    bool public failExecution;

    function basket() external view returns (address[5] memory) {
        return GenesisVaultMock(vault).basket();
    }

    constructor(
        address vault_,
        address metf_,
        address feeCollector_,
        address weth_,
        address genesis_,
        address seed_,
        address[5] memory pools_,
        Venue venue_,
        bytes32 routeHash_
    ) {
        vault = vault_;
        metf = metf_;
        feeCollector = feeCollector_;
        weth = weth_;
        genesisEscrow = genesis_;
        liquiditySeedEscrow = seed_;
        expectedRouteHash = routeHash_;
        for (uint256 i; i < 5; ++i) {
            _routes[i] = Route(venue_, pools_[i], venue_ == Venue.V3 ? 3_000 : 0, pools_[i].codehash);
        }
    }

    function routes(uint256 index) external view returns (Venue, address, uint24, bytes32) {
        Route memory route = _routes[index];
        return (route.venue, route.pool, route.fee, route.poolCodehash);
    }

    function setRoute(uint256 index, Venue venue, address pool) external {
        _routes[index] = Route(venue, pool, venue == Venue.V3 ? 3_000 : 0, pool.codehash);
    }

    function computeRouteHash() external view returns (bytes32) {
        return expectedRouteHash;
    }

    function finalizeRoutes() external {
        routeHash = expectedRouteHash;
        routesFinalized = true;
    }

    function setFailExecution(bool status) external {
        failExecution = status;
    }

    function executeGenesisBasket(uint256[5] calldata minTokenOut)
        external
        payable
        returns (uint256[5] memory received)
    {
        require(msg.sender == genesisEscrow, "ONLY_GENESIS");
        require(!failExecution, "EXECUTION_FAIL");
        require(msg.value != 0 && msg.value % 5 == 0, "SPLIT");
        address[5] memory assets = GenesisVaultMock(vault).basket();
        uint256 leg = msg.value / 5;
        for (uint256 i; i < 5; ++i) {
            require(leg >= minTokenOut[i], "MIN_OUT");
            GenesisTokenMock(assets[i]).mint(genesisEscrow, leg);
            received[i] = leg;
        }
    }
}

contract GenesisFeeCollectorMock {
    enum FeeSourceMode {
        None,
        Payable,
        AccountOnly
    }

    mapping(address => FeeSourceMode) private _modes;
    bool public sourcesFinalized;
    uint256 public totalProjectFeesReceived;
    bool public failRecord;

    function configure(address zap, address hook, address genesis) external {
        _modes[zap] = FeeSourceMode.Payable;
        _modes[hook] = FeeSourceMode.AccountOnly;
        _modes[genesis] = FeeSourceMode.Payable;
        sourcesFinalized = true;
    }

    function sourceMode(address source) external view returns (FeeSourceMode) {
        return _modes[source];
    }

    function setMode(address source, FeeSourceMode mode) external {
        _modes[source] = mode;
    }

    function setFailRecord(bool status) external {
        failRecord = status;
    }

    function recordProjectFee(uint256 amount) external payable {
        require(!failRecord, "FEE_FAIL");
        require(sourcesFinalized && _modes[msg.sender] == FeeSourceMode.Payable, "SOURCE");
        require(msg.value == amount, "VALUE");
        totalProjectFeesReceived += amount;
    }
}

contract GenesisHookMock {
    address public immutable feeCollector;
    address public immutable metfCurrency;

    constructor(address collector_, address metf_) {
        feeCollector = collector_;
        metfCurrency = metf_;
    }
}

contract GenesisPositionManagerMock {
    mapping(uint256 => address) public ownerOf;

    function setOwner(uint256 tokenId, address owner) external {
        ownerOf[tokenId] = owner;
    }
}

contract GenesisLockMock {
    address public immutable positionManager;
    address public immutable seedEscrow;
    uint256 public lockedTokenId;

    constructor(address positionManager_, address seed_) {
        positionManager = positionManager_;
        seedEscrow = seed_;
    }

    function setLockedTokenId(uint256 tokenId) external {
        lockedTokenId = tokenId;
    }
}

contract GenesisSeedMock {
    address public immutable founder;
    address public immutable positionManager;
    address public lock;
    address public vault;
    address public metf;
    address public zap;
    address public genesisEscrow;
    uint256 public prefundedETH;
    bytes32 public seedConfigHash;
    uint256 public requiredFounderNotional;
    address public setupAuthority = address(1);
    bool public systemConfigured;

    constructor(address founder_, address positionManager_) {
        founder = founder_;
        positionManager = positionManager_;
    }

    function setLock(address lock_) external {
        lock = lock_;
    }

    function setSeedConfigHash(bytes32 hash_) external {
        seedConfigHash = hash_;
    }

    function setRequiredFounderNotional(uint256 amount) external {
        requiredFounderNotional = amount;
    }

    function setPrefundedETH(uint256 amount) external {
        prefundedETH = amount;
    }

    function configure(address vault_, address metf_, address zap_, address genesis_) external {
        vault = vault_;
        metf = metf_;
        zap = zap_;
        genesisEscrow = genesis_;
        systemConfigured = true;
        setupAuthority = address(0);
    }

    function fund() external payable {
        prefundedETH += msg.value;
    }

    function callFinalize(uint256 tokenId) external {
        IGenesisFinalizeCallback(genesisEscrow).finalizeLiquidity(tokenId);
    }
}

contract ForceETH {
    constructor() payable {}

    function force(address payable receiver) external {
        selfdestruct(receiver);
    }
}

contract GenesisCreate2Factory {
    function deploy(bytes memory initCode, bytes32 salt) external returns (address deployed) {
        assembly ("memory-safe") {
            deployed := create2(0, add(initCode, 0x20), mload(initCode), salt)
        }
        require(deployed != address(0), "CREATE2_FAILED");
    }
}

contract GenesisRealVaultFactory {
    function deploy(address[5] memory basket, address guardian, address setupAuthority, bytes32 commitment)
        external
        returns (BasketVault vault, METF metf)
    {
        vault = new BasketVault(basket, guardian, setupAuthority, commitment);
        metf = new METF("Meme ETF", "mETF", address(vault));
    }
}
