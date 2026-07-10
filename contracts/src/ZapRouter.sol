// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {RouteTypes} from "./libraries/RouteTypes.sol";
import {MeasuredTransfer} from "./libraries/MeasuredTransfer.sol";

interface IZapVaultRouteView {
    function basket() external view returns (address[5] memory);
}

interface IZapV2Factory {
    function getPair(address tokenA, address tokenB) external view returns (address pair);
}

interface IZapV3Factory {
    function getPool(address tokenA, address tokenB, uint24 fee) external view returns (address pool);
    function feeAmountTickSpacing(uint24 fee) external view returns (int24 tickSpacing);
}

interface IZapFeeCollector {
    function recordProjectFee(uint256 amount) external payable;
}

interface IZapVault is IZapVaultRouteView {
    function mint(uint256[5] calldata maxAmounts, uint256 minShares, address receiver)
        external
        returns (uint256 shares, uint256[5] memory usedAmounts);

    function redeem(uint256 shares, uint256[5] calldata minAmounts, address assetReceiver, address claimOwner)
        external
        returns (uint256[5] memory paid, uint256[5] memory deferredUnitsAdded);
}

interface IZapV2Router {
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

interface IZapV3Router {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
}

interface IZapWeth is IERC20 {
    function withdraw(uint256 amount) external;
}

/// @title ZapRouter
/// @notice Immutable Phase-0 convenience path between native ETH and the five-coin basket.
contract ZapRouter is ReentrancyGuard {
    using SafeERC20 for IERC20;

    uint256 public constant PROJECT_FEE_BPS = 100;
    uint256 public constant BPS_DENOMINATOR = 10_000;
    uint256 internal constant SALE_LEG_GAS = 1_500_000;
    uint256 internal constant TOKEN_RETURN_GAS = 1_000_000;
    uint256 public constant INVENTORY_UNIT_SCALE = 1e18;
    bytes32 internal constant EMPTY_CODEHASH = keccak256("");

    struct ZapOutState {
        uint256[5] balancesBefore;
        uint256[5] acquired;
        uint256[5] expectedBalances;
        uint256 wethBefore;
        uint256 aggregateWeth;
    }

    struct ClaimState {
        uint256 tokenIndex;
        uint256 availableUnits;
        uint256 payout;
        uint256[5] balancesBefore;
    }

    struct Config {
        address vault;
        address metf;
        address feeCollector;
        address weth;
        address v2Router;
        address v2Factory;
        address v3Router;
        address v3Factory;
        address genesisEscrow;
        address liquiditySeedEscrow;
        address setupAuthority;
        bytes32 vaultCodehash;
        bytes32 metfCodehash;
        bytes32 feeCollectorCodehash;
        bytes32 wethCodehash;
        bytes32 v2RouterCodehash;
        bytes32 v2FactoryCodehash;
        bytes32 v3RouterCodehash;
        bytes32 v3FactoryCodehash;
        bytes32 genesisEscrowCodehash;
        bytes32 liquiditySeedEscrowCodehash;
    }

    address public immutable vault;
    address public immutable metf;
    address public immutable feeCollector;
    address public immutable weth;
    address public immutable v2Router;
    address public immutable v2Factory;
    address public immutable v3Router;
    address public immutable v3Factory;
    address public immutable genesisEscrow;
    address public immutable liquiditySeedEscrow;

    bytes32 public immutable vaultCodehash;
    bytes32 public immutable metfCodehash;
    bytes32 public immutable feeCollectorCodehash;
    bytes32 public immutable wethCodehash;
    bytes32 public immutable v2RouterCodehash;
    bytes32 public immutable v2FactoryCodehash;
    bytes32 public immutable v3RouterCodehash;
    bytes32 public immutable v3FactoryCodehash;
    bytes32 public immutable genesisEscrowCodehash;
    bytes32 public immutable liquiditySeedEscrowCodehash;

    address[5] private _basket;
    RouteTypes.Route[5] public routes;
    address public setupAuthority;
    bool public routesFinalized;
    bytes32 public routeHash;
    uint8 private _configuredMask;
    mapping(address user => mapping(address token => uint256 units)) public failedSaleUnits;
    mapping(address token => uint256 units) public totalFailedSaleUnits;

    error OnlySetupAuthority();
    error RoutesAlreadyFinalized();
    error InvalidRouteIndex();
    error RoutesIncomplete();
    error RouteHashMismatch();
    error PoolCodehashChanged();
    error ZeroAddress();
    error ZeroCodehash();
    error DuplicateDependency();
    error DependencyCodehashChanged();
    error InvalidSystemGraph();
    error InvalidBasket();
    error InvalidRouterEndpoint();
    error InvalidRoute();
    error InvalidPool();
    error RoutesNotFinalized();
    error InvalidReceiver();
    error InvalidEthSplit();
    error TokenSlippage();
    error TokenRefundFailed();
    error OnlyGenesisEscrow();
    error OnlyLiquiditySeedEscrow();
    error ZeroShares();
    error OnlySelf();
    error IncompleteSaleDebit();
    error NoSaleProceeds();
    error EthSlippage();
    error EthTransferFailed();
    error InvalidEthUnwrap();
    error ZeroInventoryUnits();
    error InventoryBalanceChanged();
    error UnknownConstituent();
    error ZeroClaimUnits();
    error InsufficientClaimUnits();
    error NoClaimProgress();

    event ZappedIn(
        address indexed caller, address indexed receiver, uint256 grossEth, uint256 projectFee, uint256 shares
    );
    event GenesisBasketExecuted(uint256 grossEth, uint256[5] received);
    event SeedBasketExecuted(uint256 grossEth, uint256[5] received);
    event ZappedOut(
        address indexed caller,
        address indexed receiver,
        uint256 shares,
        uint256 grossEth,
        uint256 projectFee,
        uint256 netEth
    );
    event FailedSaleReturned(address indexed user, address indexed token, uint256 debit, uint256 credit);
    event FailedSaleUnitsBooked(address indexed user, address indexed token, uint256 assets, uint256 units);
    event FailedSaleUnitsClaimed(
        address indexed user,
        address indexed receiver,
        address indexed token,
        uint256 units,
        uint256 debit,
        uint256 credit
    );
    event RouteSet(
        uint8 indexed index,
        address indexed token,
        RouteTypes.Venue venue,
        address pool,
        uint24 fee,
        bytes32 poolCodehash
    );
    event RoutesFinalized(bytes32 indexed routeHash);

    constructor(Config memory config_) {
        _validateConfig(config_);

        vault = config_.vault;
        metf = config_.metf;
        feeCollector = config_.feeCollector;
        weth = config_.weth;
        v2Router = config_.v2Router;
        v2Factory = config_.v2Factory;
        v3Router = config_.v3Router;
        v3Factory = config_.v3Factory;
        genesisEscrow = config_.genesisEscrow;
        liquiditySeedEscrow = config_.liquiditySeedEscrow;
        setupAuthority = config_.setupAuthority;

        vaultCodehash = config_.vaultCodehash;
        metfCodehash = config_.metfCodehash;
        feeCollectorCodehash = config_.feeCollectorCodehash;
        wethCodehash = config_.wethCodehash;
        v2RouterCodehash = config_.v2RouterCodehash;
        v2FactoryCodehash = config_.v2FactoryCodehash;
        v3RouterCodehash = config_.v3RouterCodehash;
        v3FactoryCodehash = config_.v3FactoryCodehash;
        genesisEscrowCodehash = config_.genesisEscrowCodehash;
        liquiditySeedEscrowCodehash = config_.liquiditySeedEscrowCodehash;

        _basket = IZapVaultRouteView(config_.vault).basket();
        _validateBasket(_basket, config_.weth);
        if (_readAddress(config_.metf, bytes4(keccak256("vault()"))) != config_.vault) {
            revert InvalidSystemGraph();
        }
        _validateOptionalVaultGraph(config_.vault, config_.metf, config_.genesisEscrow, config_.liquiditySeedEscrow);
        _validateRouterEndpoints(config_.v2Router, config_.v2Factory, config_.v3Router, config_.v3Factory, config_.weth);
    }

    function setRoute(uint8 index, RouteTypes.Route calldata route) external {
        _onlySetupAuthority();
        if (routesFinalized) revert RoutesAlreadyFinalized();
        if (index >= 5) revert InvalidRouteIndex();
        routes[index] = route;
        // Bit `index` is intentionally selected from the one-bit mask.
        // forge-lint: disable-next-line(incorrect-shift)
        _configuredMask |= uint8(1 << index);
        emit RouteSet(index, _basket[index], route.venue, route.pool, route.fee, route.poolCodehash);
    }

    function finalizeRoutes(bytes32 expectedRouteHash) external {
        _onlySetupAuthority();
        if (routesFinalized) revert RoutesAlreadyFinalized();
        if (_configuredMask != 0x1f) revert RoutesIncomplete();
        _validateRuntimeGraph();
        for (uint256 i; i < 5; ++i) {
            _validateRoute(uint8(i), routes[i]);
        }
        bytes32 computed = computeRouteHash();
        if (computed != expectedRouteHash) revert RouteHashMismatch();
        routeHash = computed;
        routesFinalized = true;
        delete setupAuthority;
        emit RoutesFinalized(computed);
    }

    function computeRouteHash() public view returns (bytes32) {
        RouteTypes.Route[5] memory routeSet;
        for (uint256 i; i < 5; ++i) {
            routeSet[i] = routes[i];
        }
        RouteTypes.Domain memory domain = RouteTypes.Domain({
            chainId: block.chainid,
            router: address(this),
            vault: vault,
            metf: metf,
            feeCollector: feeCollector,
            weth: weth,
            v2Router: v2Router,
            v2Factory: v2Factory,
            v3Router: v3Router,
            v3Factory: v3Factory,
            genesisEscrow: genesisEscrow,
            liquiditySeedEscrow: liquiditySeedEscrow,
            infrastructureCommitment: infrastructureCommitment()
        });
        return RouteTypes.hash(domain, _basket, routeSet);
    }

    function infrastructureCommitment() public view returns (bytes32) {
        bytes32 addressesHash = keccak256(
            abi.encode(
                vault,
                metf,
                feeCollector,
                weth,
                v2Router,
                v2Factory,
                v3Router,
                v3Factory,
                genesisEscrow,
                liquiditySeedEscrow
            )
        );
        bytes32 codehashesHash = keccak256(
            abi.encode(
                vaultCodehash,
                metfCodehash,
                feeCollectorCodehash,
                wethCodehash,
                v2RouterCodehash,
                v2FactoryCodehash,
                v3RouterCodehash,
                v3FactoryCodehash,
                genesisEscrowCodehash,
                liquiditySeedEscrowCodehash
            )
        );
        return keccak256(abi.encode(addressesHash, codehashesHash));
    }

    function basket() external view returns (address[5] memory) {
        return _basket;
    }

    function zapIn(uint256[5] calldata ethSplits, uint256[5] calldata minTokenOut, uint256 minShares, address receiver)
        external
        payable
        nonReentrant
        returns (uint256 shares)
    {
        if (receiver == address(0) || receiver == address(this)) revert InvalidReceiver();
        _requireExecutableRoutes();

        uint256 fee = Math.mulDiv(msg.value, PROJECT_FEE_BPS, BPS_DENOMINATOR);
        uint256 netEth = msg.value - fee;
        uint256 splitTotal;
        for (uint256 i; i < 5; ++i) {
            splitTotal += ethSplits[i];
        }
        if (splitTotal != netEth) revert InvalidEthSplit();

        if (fee != 0) IZapFeeCollector(feeCollector).recordProjectFee{value: fee}(fee);
        shares = _buyAndMint(ethSplits, minTokenOut, minShares, receiver, msg.sender);
        emit ZappedIn(msg.sender, receiver, msg.value, fee, shares);
    }

    function executeSeedBasket(uint256[5] calldata minTokenOut)
        external
        payable
        nonReentrant
        returns (uint256[5] memory received)
    {
        if (msg.sender != liquiditySeedEscrow) revert OnlyLiquiditySeedEscrow();
        _requireExecutableRoutes();
        if (msg.value == 0 || msg.value % 5 != 0) revert InvalidEthSplit();

        uint256 ethPerLeg = msg.value / 5;
        uint256[5] memory balancesBefore;
        for (uint256 i; i < 5; ++i) {
            balancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], msg.sender);
        }
        for (uint256 i; i < 5; ++i) {
            received[i] = _swapEthForToken(uint8(i), ethPerLeg, minTokenOut[i], msg.sender);
        }
        for (uint256 i; i < 5; ++i) {
            balancesBefore[i] += received[i];
        }
        _requireTokenBalancesAt(msg.sender, balancesBefore);

        emit SeedBasketExecuted(msg.value, received);
    }

    function executeGenesisBasket(uint256[5] calldata minTokenOut)
        external
        payable
        nonReentrant
        returns (uint256[5] memory received)
    {
        if (msg.sender != genesisEscrow) revert OnlyGenesisEscrow();
        _requireExecutableRoutes();
        if (msg.value == 0 || msg.value % 5 != 0) revert InvalidEthSplit();

        uint256 ethPerLeg = msg.value / 5;
        uint256[5] memory balancesBefore;
        for (uint256 i; i < 5; ++i) {
            balancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], genesisEscrow);
        }
        for (uint256 i; i < 5; ++i) {
            received[i] = _swapEthForToken(uint8(i), ethPerLeg, minTokenOut[i], genesisEscrow);
        }
        for (uint256 i; i < 5; ++i) {
            balancesBefore[i] += received[i];
        }
        _requireTokenBalancesAt(genesisEscrow, balancesBefore);
        emit GenesisBasketExecuted(msg.value, received);
    }

    function zapOut(uint256 shares, uint256[5] calldata minEthPerLeg, uint256 minTotalEth, address receiver)
        external
        nonReentrant
        returns (uint256 ethOut)
    {
        if (receiver == address(0) || receiver == address(this)) revert InvalidReceiver();
        if (shares == 0) revert ZeroShares();
        _requireExecutableRoutes();

        IERC20(metf).safeTransferFrom(msg.sender, address(this), shares);
        ZapOutState memory state;
        for (uint256 i; i < 5; ++i) {
            state.balancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
        state.wethBefore = MeasuredTransfer.balanceOf(weth, address(this));

        uint256[5] memory zeroMinimums;
        (uint256[5] memory paid,) = IZapVault(vault).redeem(shares, zeroMinimums, address(this), msg.sender);

        for (uint256 i; i < 5; ++i) {
            state.expectedBalances[i] = state.balancesBefore[i] + paid[i];
            uint256 balanceAfterRedeem = MeasuredTransfer.balanceOf(_basket[i], address(this));
            if (balanceAfterRedeem != state.expectedBalances[i]) revert InventoryBalanceChanged();
            state.acquired[i] = paid[i];
        }
        if (MeasuredTransfer.balanceOf(weth, address(this)) != state.wethBefore) revert InventoryBalanceChanged();

        for (uint256 i; i < 5; ++i) {
            if (state.acquired[i] == 0) continue;

            try this.executeSaleLeg{gas: SALE_LEG_GAS}(uint8(i), state.acquired[i], minEthPerLeg[i]) returns (
                uint256 wethOut
            ) {
                state.aggregateWeth += wethOut;
                state.expectedBalances[i] = state.balancesBefore[i];
            } catch {
                try this.executeTokenReturn{gas: TOKEN_RETURN_GAS}(_basket[i], msg.sender, state.acquired[i]) returns (
                    uint256 debit, uint256 credit
                ) {
                    emit FailedSaleReturned(msg.sender, _basket[i], debit, credit);
                    state.expectedBalances[i] = state.balancesBefore[i];
                } catch {
                    _bookFailedSale(msg.sender, _basket[i], state.acquired[i], state.balancesBefore[i]);
                }
            }
            _requireZapOutBalances(state.expectedBalances, state.wethBefore + state.aggregateWeth);
        }

        uint256 finalWeth = MeasuredTransfer.balanceOf(weth, address(this));
        if (finalWeth < state.wethBefore || finalWeth - state.wethBefore != state.aggregateWeth) {
            revert NoSaleProceeds();
        }
        uint256 fee = Math.mulDiv(state.aggregateWeth, PROJECT_FEE_BPS, BPS_DENOMINATOR);
        ethOut = state.aggregateWeth - fee;
        if (ethOut < minTotalEth) revert EthSlippage();

        uint256 ethBefore = address(this).balance;
        if (state.aggregateWeth != 0) IZapWeth(weth).withdraw(state.aggregateWeth);
        if (address(this).balance - ethBefore != state.aggregateWeth) revert InvalidEthUnwrap();
        if (fee != 0) IZapFeeCollector(feeCollector).recordProjectFee{value: fee}(fee);
        if (ethOut != 0) {
            (bool sent,) = payable(receiver).call{value: ethOut}("");
            if (!sent) revert EthTransferFailed();
        }

        emit ZappedOut(msg.sender, receiver, shares, state.aggregateWeth, fee, ethOut);
    }

    function executeSaleLeg(uint8 index, uint256 amountIn, uint256 minWethOut) external returns (uint256 wethOut) {
        if (msg.sender != address(this)) revert OnlySelf();
        if (index >= 5 || amountIn == 0) revert InvalidRoute();

        address token = _basket[index];
        RouteTypes.Route memory route = routes[index];
        uint256[5] memory tokenBalancesBefore;
        for (uint256 i; i < 5; ++i) {
            tokenBalancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
        uint256 wethBefore = MeasuredTransfer.balanceOf(weth, address(this));
        address swapRouter = route.venue == RouteTypes.Venue.V2 ? v2Router : v3Router;
        IERC20(token).forceApprove(swapRouter, amountIn);

        if (route.venue == RouteTypes.Venue.V2) {
            address[] memory path = new address[](2);
            path[0] = token;
            path[1] = weth;
            IZapV2Router(v2Router).swapExactTokensForTokens(amountIn, 0, path, address(this), block.timestamp);
        } else {
            IZapV3Router(v3Router)
                .exactInputSingle(
                    IZapV3Router.ExactInputSingleParams({
                    tokenIn: token,
                    tokenOut: weth,
                    fee: route.fee,
                    recipient: address(this),
                    amountIn: amountIn,
                    amountOutMinimum: 0,
                    sqrtPriceLimitX96: 0
                })
                );
        }
        IERC20(token).forceApprove(swapRouter, 0);

        if (tokenBalancesBefore[index] < amountIn) revert IncompleteSaleDebit();
        tokenBalancesBefore[index] -= amountIn;
        _requireTokenBalances(tokenBalancesBefore);
        uint256 wethAfter = MeasuredTransfer.balanceOf(weth, address(this));
        if (wethAfter <= wethBefore) revert NoSaleProceeds();
        wethOut = wethAfter - wethBefore;
        if (wethOut < minWethOut) revert TokenSlippage();
    }

    function executeTokenReturn(address token, address receiver, uint256 amount)
        external
        returns (uint256 debit, uint256 credit)
    {
        if (msg.sender != address(this)) revert OnlySelf();
        uint256 tokenIndex = _constituentIndex(token);
        uint256[5] memory tokenBalancesBefore;
        for (uint256 i; i < 5; ++i) {
            tokenBalancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
        MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(token, receiver, amount);
        if (result.debit != amount || result.credit != amount) revert TokenRefundFailed();
        tokenBalancesBefore[tokenIndex] -= amount;
        _requireTokenBalances(tokenBalancesBefore);
        return (result.debit, result.credit);
    }

    function previewFailedLegClaim(address user, address token, uint256 units)
        external
        view
        returns (bool queryable, uint256 availableUnits, uint256 totalUnits, uint256 payout)
    {
        _requireConstituent(token);
        if (units == 0) revert ZeroClaimUnits();
        availableUnits = failedSaleUnits[user][token];
        if (units > availableUnits) revert InsufficientClaimUnits();
        totalUnits = totalFailedSaleUnits[token];
        uint256 liveInventory;
        (queryable, liveInventory) = MeasuredTransfer.tryBalanceOf(token, address(this));
        if (queryable) payout = Math.mulDiv(units, liveInventory + 1, totalUnits + INVENTORY_UNIT_SCALE);
    }

    function claimFailedLeg(address token, uint256 units, address receiver, uint256 minNet)
        external
        nonReentrant
        returns (uint256 debit, uint256 credit)
    {
        if (receiver == address(0) || receiver == address(this)) revert InvalidReceiver();
        ClaimState memory state;
        state.tokenIndex = _constituentIndex(token);
        if (units == 0) revert ZeroClaimUnits();
        state.availableUnits = failedSaleUnits[msg.sender][token];
        if (units > state.availableUnits) revert InsufficientClaimUnits();

        for (uint256 i; i < 5; ++i) {
            state.balancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
        state.payout = Math.mulDiv(
            units, state.balancesBefore[state.tokenIndex] + 1, totalFailedSaleUnits[token] + INVENTORY_UNIT_SCALE
        );
        if (state.payout == 0) revert NoClaimProgress();

        failedSaleUnits[msg.sender][token] = state.availableUnits - units;
        totalFailedSaleUnits[token] -= units;
        MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(token, receiver, state.payout);
        if (result.debit != state.payout || result.credit == 0 || result.credit < minNet) revert NoClaimProgress();
        debit = result.debit;
        credit = result.credit;
        state.balancesBefore[state.tokenIndex] -= state.payout;
        _requireTokenBalances(state.balancesBefore);
        emit FailedSaleUnitsClaimed(msg.sender, receiver, token, units, debit, credit);
    }

    function _bookFailedSale(address user, address token, uint256 assets, uint256 inventoryBefore) internal {
        uint256 liveBalance = MeasuredTransfer.balanceOf(token, address(this));
        if (liveBalance != inventoryBefore + assets) revert InventoryBalanceChanged();
        uint256 totalUnits = totalFailedSaleUnits[token];
        uint256 units = Math.mulDiv(assets, totalUnits + INVENTORY_UNIT_SCALE, inventoryBefore + 1);
        if (units == 0) revert ZeroInventoryUnits();
        failedSaleUnits[user][token] += units;
        totalFailedSaleUnits[token] = totalUnits + units;
        emit FailedSaleUnitsBooked(user, token, assets, units);
    }

    function _requireConstituent(address token) internal view {
        _constituentIndex(token);
    }

    function _constituentIndex(address token) internal view returns (uint256 index) {
        for (uint256 i; i < 5; ++i) {
            if (_basket[i] == token) return i;
        }
        revert UnknownConstituent();
    }

    function _onlySetupAuthority() internal view {
        if (msg.sender != setupAuthority || setupAuthority == address(0)) revert OnlySetupAuthority();
    }

    function _buyAndMint(
        uint256[5] calldata ethSplits,
        uint256[5] calldata minTokenOut,
        uint256 minShares,
        address receiver,
        address refundReceiver
    ) internal returns (uint256 shares) {
        uint256[5] memory balancesBefore;
        uint256[5] memory acquired;
        for (uint256 i; i < 5; ++i) {
            balancesBefore[i] = MeasuredTransfer.balanceOf(_basket[i], address(this));
        }
        for (uint256 i; i < 5; ++i) {
            acquired[i] = _swapEthForToken(uint8(i), ethSplits[i], minTokenOut[i], address(this));
            IERC20(_basket[i]).forceApprove(vault, acquired[i]);
        }

        uint256[5] memory expectedAfterBuys;
        for (uint256 i; i < 5; ++i) {
            expectedAfterBuys[i] = balancesBefore[i] + acquired[i];
        }
        _requireTokenBalances(expectedAfterBuys);

        uint256[5] memory usedAmounts;
        (shares, usedAmounts) = IZapVault(vault).mint(acquired, minShares, receiver);
        uint256[5] memory expectedAfterMint;
        for (uint256 i; i < 5; ++i) {
            if (usedAmounts[i] > acquired[i]) revert TokenRefundFailed();
            expectedAfterMint[i] = balancesBefore[i] + acquired[i] - usedAmounts[i];
        }
        _requireTokenBalances(expectedAfterMint);

        for (uint256 i; i < 5; ++i) {
            IERC20(_basket[i]).forceApprove(vault, 0);
            uint256 refund = acquired[i] - usedAmounts[i];
            if (refund == 0) continue;
            MeasuredTransfer.PushResult memory result = MeasuredTransfer.push(_basket[i], refundReceiver, refund);
            if (result.debit != refund || result.credit != refund) revert TokenRefundFailed();
        }
        _requireTokenBalances(balancesBefore);
    }

    function _swapEthForToken(uint8 index, uint256 ethIn, uint256 minTokenOut, address recipient)
        internal
        returns (uint256 received)
    {
        if (ethIn == 0) revert InvalidEthSplit();
        address token = _basket[index];
        uint256 balanceBefore = MeasuredTransfer.balanceOf(token, recipient);
        RouteTypes.Route memory route = routes[index];

        if (route.venue == RouteTypes.Venue.V2) {
            address[] memory path = new address[](2);
            path[0] = weth;
            path[1] = token;
            IZapV2Router(v2Router).swapExactETHForTokens{value: ethIn}(0, path, recipient, block.timestamp);
        } else {
            IZapV3Router(v3Router).exactInputSingle{value: ethIn}(
                IZapV3Router.ExactInputSingleParams({
                    tokenIn: weth,
                    tokenOut: token,
                    fee: route.fee,
                    recipient: recipient,
                    amountIn: ethIn,
                    amountOutMinimum: 0,
                    sqrtPriceLimitX96: 0
                })
            );
        }

        uint256 balanceAfter = MeasuredTransfer.balanceOf(token, recipient);
        if (balanceAfter <= balanceBefore) revert TokenSlippage();
        received = balanceAfter - balanceBefore;
        if (received < minTokenOut) revert TokenSlippage();
    }

    function _requireExecutableRoutes() internal view {
        if (!routesFinalized) revert RoutesNotFinalized();
        _validateRuntimeGraph();
        for (uint256 i; i < 5; ++i) {
            _validateRoute(uint8(i), routes[i]);
        }
    }

    function _requireTokenBalances(uint256[5] memory expected) internal view {
        _requireTokenBalancesAt(address(this), expected);
    }

    function _requireTokenBalancesAt(address account, uint256[5] memory expected) internal view {
        for (uint256 i; i < 5; ++i) {
            if (MeasuredTransfer.balanceOf(_basket[i], account) != expected[i]) {
                revert InventoryBalanceChanged();
            }
        }
    }

    function _requireZapOutBalances(uint256[5] memory expectedTokenBalances, uint256 expectedWeth) internal view {
        _requireTokenBalances(expectedTokenBalances);
        if (MeasuredTransfer.balanceOf(weth, address(this)) != expectedWeth) revert InventoryBalanceChanged();
    }

    function _validateConfig(Config memory config_) internal view {
        address[10] memory dependencies = [
            config_.vault,
            config_.metf,
            config_.feeCollector,
            config_.weth,
            config_.v2Router,
            config_.v2Factory,
            config_.v3Router,
            config_.v3Factory,
            config_.genesisEscrow,
            config_.liquiditySeedEscrow
        ];
        bytes32[10] memory codehashes = [
            config_.vaultCodehash,
            config_.metfCodehash,
            config_.feeCollectorCodehash,
            config_.wethCodehash,
            config_.v2RouterCodehash,
            config_.v2FactoryCodehash,
            config_.v3RouterCodehash,
            config_.v3FactoryCodehash,
            config_.genesisEscrowCodehash,
            config_.liquiditySeedEscrowCodehash
        ];
        if (config_.setupAuthority == address(0)) revert ZeroAddress();

        for (uint256 i; i < dependencies.length; ++i) {
            if (dependencies[i] == address(0)) revert ZeroAddress();
            if (codehashes[i] == bytes32(0) || codehashes[i] == EMPTY_CODEHASH) revert ZeroCodehash();
            for (uint256 j; j < i; ++j) {
                if (dependencies[i] == dependencies[j]) revert DuplicateDependency();
            }
            // Genesis and Seed may be deterministic addresses whose code is deployed later.
            if (i < 8 && dependencies[i].code.length == 0) revert DependencyCodehashChanged();
            if (i < 8 || dependencies[i].code.length != 0) {
                if (dependencies[i].codehash != codehashes[i]) revert DependencyCodehashChanged();
            }
        }
    }

    function _validateBasket(address[5] memory basket_, address weth_) internal view {
        for (uint256 i; i < 5; ++i) {
            if (basket_[i] == address(0) || basket_[i] == weth_ || basket_[i].code.length == 0) revert InvalidBasket();
            for (uint256 j; j < i; ++j) {
                if (basket_[i] == basket_[j]) revert InvalidBasket();
            }
        }
    }

    function _validateOptionalVaultGraph(address vault_, address metf_, address genesis_, address seed_) internal view {
        address configuredMetf = _readOptionalAddress(vault_, bytes4(keccak256("metf()")));
        address configuredGenesis = _readOptionalAddress(vault_, bytes4(keccak256("genesisEscrow()")));
        address configuredSeed = _readOptionalAddress(vault_, bytes4(keccak256("liquiditySeedEscrow()")));
        if (configuredMetf != address(0) && configuredMetf != metf_) revert InvalidSystemGraph();
        if (configuredGenesis != address(0) && configuredGenesis != genesis_) revert InvalidSystemGraph();
        if (configuredSeed != address(0) && configuredSeed != seed_) revert InvalidSystemGraph();
    }

    function _validateRuntimeGraph() internal view {
        _requireCodehash(vault, vaultCodehash);
        _requireCodehash(metf, metfCodehash);
        _requireCodehash(feeCollector, feeCollectorCodehash);
        _requireCodehash(weth, wethCodehash);
        _requireCodehash(v2Router, v2RouterCodehash);
        _requireCodehash(v2Factory, v2FactoryCodehash);
        _requireCodehash(v3Router, v3RouterCodehash);
        _requireCodehash(v3Factory, v3FactoryCodehash);
        _requireCodehash(genesisEscrow, genesisEscrowCodehash);
        _requireCodehash(liquiditySeedEscrow, liquiditySeedEscrowCodehash);

        if (
            _readAddress(metf, bytes4(keccak256("vault()"))) != vault
                || _readAddress(vault, bytes4(keccak256("metf()"))) != metf
                || _readAddress(vault, bytes4(keccak256("genesisEscrow()"))) != genesisEscrow
                || _readAddress(vault, bytes4(keccak256("liquiditySeedEscrow()"))) != liquiditySeedEscrow
                || _readAddressAllowZero(feeCollector, bytes4(keccak256("setupAuthority()"))) != address(0)
        ) revert InvalidSystemGraph();

        _validateRouterEndpoints(v2Router, v2Factory, v3Router, v3Factory, weth);
    }

    function _validateRouterEndpoints(
        address v2Router_,
        address v2Factory_,
        address v3Router_,
        address v3Factory_,
        address weth_
    ) internal view {
        if (
            _readAddress(v2Router_, bytes4(keccak256("factory()"))) != v2Factory_
                || _readAddress(v2Router_, bytes4(keccak256("WETH()"))) != weth_
                || _readAddress(v3Router_, bytes4(keccak256("factory()"))) != v3Factory_
                || _readAddress(v3Router_, bytes4(keccak256("WETH9()"))) != weth_
        ) revert InvalidRouterEndpoint();
    }

    function _validateRoute(uint8 index, RouteTypes.Route memory route) internal view {
        if (route.venue == RouteTypes.Venue.None || route.pool == address(0)) revert InvalidRoute();
        if (route.poolCodehash == bytes32(0) || route.pool.codehash != route.poolCodehash) {
            revert PoolCodehashChanged();
        }

        address token = _basket[index];
        address expectedPool;
        if (route.venue == RouteTypes.Venue.V2) {
            if (route.fee != 0) revert InvalidRoute();
            expectedPool = IZapV2Factory(v2Factory).getPair(token, weth);
        } else {
            if (route.fee == 0 || route.fee >= 1_000_000) revert InvalidRoute();
            if (IZapV3Factory(v3Factory).feeAmountTickSpacing(route.fee) <= 0) revert InvalidRoute();
            expectedPool = IZapV3Factory(v3Factory).getPool(token, weth, route.fee);
            if (_readUint24(route.pool, bytes4(keccak256("fee()"))) != route.fee) revert InvalidPool();
        }
        if (expectedPool != route.pool) revert InvalidPool();
        address expectedFactory = route.venue == RouteTypes.Venue.V2 ? v2Factory : v3Factory;
        if (_readAddress(route.pool, bytes4(keccak256("factory()"))) != expectedFactory) revert InvalidPool();

        address token0 = _readAddress(route.pool, bytes4(keccak256("token0()")));
        address token1 = _readAddress(route.pool, bytes4(keccak256("token1()")));
        if (!((token0 == token && token1 == weth) || (token0 == weth && token1 == token))) revert InvalidPool();
    }

    function _requireCodehash(address target, bytes32 expected) internal view {
        if (target.code.length == 0 || target.codehash != expected) revert DependencyCodehashChanged();
    }

    function _readAddress(address target, bytes4 selector) internal view returns (address value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSelector(selector));
        if (!ok || data.length != 32) revert InvalidSystemGraph();
        value = abi.decode(data, (address));
        if (value == address(0)) revert InvalidSystemGraph();
    }

    function _readOptionalAddress(address target, bytes4 selector) internal view returns (address value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSelector(selector));
        if (!ok || data.length != 32) return address(0);
        value = abi.decode(data, (address));
    }

    function _readAddressAllowZero(address target, bytes4 selector) internal view returns (address value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSelector(selector));
        if (!ok || data.length != 32) revert InvalidSystemGraph();
        value = abi.decode(data, (address));
    }

    function _readUint24(address target, bytes4 selector) internal view returns (uint24 value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSelector(selector));
        if (!ok || data.length != 32) revert InvalidPool();
        value = abi.decode(data, (uint24));
    }

    receive() external payable {
        if (msg.sender != weth) revert InvalidEthUnwrap();
    }
}
