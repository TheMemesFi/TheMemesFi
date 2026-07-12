// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {DirectBatchPayout} from "../../src/DirectBatchPayout.sol";

interface IERC20Fork {
    function balanceOf(address account) external view returns (uint256);
    function allowance(address owner, address spender) external view returns (uint256);
    function approve(address spender, uint256 amount) external returns (bool);
}

interface IWETHFork is IERC20Fork {
    function deposit() external payable;
    function withdraw(uint256 amount) external;
}

interface IAddressBinding {
    function factory() external view returns (address);
    function WETH() external view returns (address);
    function WETH9() external view returns (address);
    function poolManager() external view returns (address);
}

interface IV2FactoryFork {
    function getPair(address tokenA, address tokenB) external view returns (address pair);
}

interface IV2PairFork {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function getReserves() external view returns (uint112 reserve0, uint112 reserve1, uint32 blockTimestampLast);
}

interface IV2RouterFork {
    function getAmountsOut(uint256 amountIn, address[] calldata path) external view returns (uint256[] memory amounts);

    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts);
}

interface IV3FactoryFork {
    function getPool(address tokenA, address tokenB, uint24 fee) external view returns (address pool);
}

interface IV3PoolFork {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function fee() external view returns (uint24);
    function liquidity() external view returns (uint128);
}

interface IV3QuoterFork {
    struct QuoteExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint256 amountIn;
        uint24 fee;
        uint160 sqrtPriceLimitX96;
    }

    function quoteExactInputSingle(QuoteExactInputSingleParams calldata params)
        external
        returns (uint256 amountOut, uint160 sqrtPriceX96After, uint32 initializedTicksCrossed, uint256 gasEstimate);
}

interface IV3RouterFork {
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
    function multicall(uint256 deadline, bytes[] calldata data) external payable returns (bytes[] memory results);
}

struct ForkPoolKey {
    address currency0;
    address currency1;
    uint24 fee;
    int24 tickSpacing;
    address hooks;
}

interface IV4QuoterFork {
    struct QuoteExactInputSingleParams {
        ForkPoolKey poolKey;
        bool zeroForOne;
        uint128 exactAmount;
        bytes hookData;
    }

    function quoteExactInputSingle(QuoteExactInputSingleParams calldata params)
        external
        returns (uint256 amountOut, uint256 gasEstimate);
}

interface IV4StateViewFork {
    function getSlot0(bytes32 poolId)
        external
        view
        returns (uint160 sqrtPriceX96, int24 tick, uint24 protocolFee, uint24 lpFee);

    function getLiquidity(bytes32 poolId) external view returns (uint128 liquidity);
}

interface IUniversalRouterFork {
    function execute(bytes calldata commands, bytes[] calldata inputs, uint256 deadline) external payable;
}

interface IPermit2Fork {
    function approve(address token, address spender, uint160 amount, uint48 expiration) external;
}

/// @notice Read-only rehearsal against a pinned Robinhood Mainnet fork.
/// @dev Every state change exists only inside Foundry's local fork. There is no broadcast path.
contract RobinhoodTenRoutesForkTest is Test {
    uint256 private constant PINNED_BLOCK = 7_862_227;
    uint256 private constant CHAIN_ID = 4_663;
    uint256 private constant INPUT_PER_ROUTE = 0.001 ether;
    uint256 private constant BPS = 10_000;
    uint256 private constant SLIPPAGE_BPS = 100;

    address private constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;

    address private constant V2_FACTORY = 0x8bcEaA40B9AcdfAedF85AdF4FF01F5Ad6517937f;
    address private constant V2_ROUTER = 0x89e5DB8B5aA49aA85AC63f691524311AEB649eba;

    address private constant V3_FACTORY = 0x1f7d7550B1b028f7571E69A784071F0205FD2EfA;
    address private constant V3_ROUTER = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address private constant V3_QUOTER = 0x33e885eD0Ec9bF04EcfB19341582aADCb4c8A9E7;

    address private constant V4_POOL_MANAGER = 0x8366a39CC670B4001A1121B8F6A443A643e40951;
    address private constant V4_QUOTER = 0x8Dc178eFB8111BB0973Dd9d722ebeFF267c98F94;
    address private constant V4_STATE_VIEW = 0xF3334192D15450CdD385c8B70e03f9A6bD9E673b;
    address private constant V4_UNIVERSAL_ROUTER = 0x8876789976dEcBfCbBbe364623C63652db8C0904;
    address private constant PERMIT2 = 0x000000000022D473030F116dDEE9F6B43aC78BA3;

    address private constant INDEX_TOKEN = 0x56910D4409F3a0C78C64DD8D0545FF0705389870;
    address private constant INDEX_HOOK = 0x2cD91bD228ff4c537031d6b8204782090c84c0cC;
    bytes32 private constant INDEX_POOL_ID = 0x00dd2df2f17d431cf3a0938f06c9cf9abc5e9643b6cc466ca3f71f3af246edf3;

    // Universal Router command 0x10 = V4_SWAP. Actions 0x06/0x0c/0x0f are
    // SWAP_EXACT_IN_SINGLE, SETTLE_ALL and TAKE_ALL respectively.
    bytes private constant V4_SWAP_COMMAND = hex"10";
    bytes private constant V4_ACTIONS = hex"060c0f";

    address private constant RECIPIENT_A = address(0x1001);
    address private constant RECIPIENT_B = address(0x1002);

    enum Venue {
        V2,
        V3,
        V4
    }

    struct Route {
        address token;
        Venue venue;
        address pool;
        uint24 fee;
        bytes32 tokenCodeHash;
        bytes32 poolCodeHash;
    }

    struct V4ExactInputSingleParams {
        ForkPoolKey poolKey;
        bool zeroForOne;
        uint128 amountIn;
        uint128 amountOutMinimum;
        uint256 minHopPriceX36;
        bytes hookData;
    }

    receive() external payable {}

    function testFork_allTenRoutesBuyPushAndSell() external {
        string memory rpc = vm.envOr("ROBINHOOD_MAINNET_RPC", string(""));
        if (bytes(rpc).length == 0) {
            vm.skip(true, "set ROBINHOOD_MAINNET_RPC to run the pinned local-fork rehearsal");
            return;
        }

        vm.createSelectFork(rpc, PINNED_BLOCK);
        assertEq(block.chainid, CHAIN_ID, "wrong fork chain");
        assertEq(block.number, PINNED_BLOCK, "wrong fork block");

        _assertInfrastructureIdentity();
        Route[10] memory routes = _routes();
        for (uint256 i; i < routes.length; ++i) {
            _assertRouteIdentity(routes[i]);
        }

        DirectBatchPayout payout = new DirectBatchPayout();
        assertEq(payout.MAX_RECIPIENTS(), 32, "unexpected payout batch bound");

        // Fake native balance and wrapped funds exist only on the local fork.
        vm.deal(address(this), 1 ether);
        IWETHFork(WETH).deposit{value: 10 * INPUT_PER_ROUTE}();
        assertEq(IERC20Fork(WETH).balanceOf(address(this)), 10 * INPUT_PER_ROUTE, "WETH funding failed");

        uint256[10] memory bought;
        for (uint256 i; i < routes.length; ++i) {
            bought[i] = _buy(routes[i]);
            assertGt(bought[i], 0, "route produced no reward token");
        }

        for (uint256 i; i < routes.length; ++i) {
            uint256 pushed = _pushExactPortion(payout, routes[i].token, bought[i], i + 1);
            uint256 sellAmount = (bought[i] - pushed) / 2;
            assertGt(sellAmount, 0, "not enough output remains for reverse route");
            _sell(routes[i], sellAmount);
        }
    }

    function _assertInfrastructureIdentity() private view {
        _assertCodeHash(WETH, 0x5706be52f64875fee65a2cec0d80e47a23d8793cbe85d214b48445e2d05f5353, "WETH");
        _assertCodeHash(V2_FACTORY, 0xbab145d02e7005f0d84c6c1639d39b799b0ea16df99ebbdaf5a14d9da820b4e0, "v2 factory");
        _assertCodeHash(V2_ROUTER, 0xbd55ea26b2f8d42a8ff151511cef92a326a9817686899fe96a8a8f81ee7fc55e, "v2 router");
        _assertCodeHash(V3_FACTORY, 0xec72b1abd1f2faee020cfea9c646bd8994f9fb389054f6e574f103a895091739, "v3 factory");
        _assertCodeHash(V3_ROUTER, 0x6f36c378e272c6324c48f045182bcb54bd8ad654cf9ebd42e8893d52c4cb25dc, "v3 router");
        _assertCodeHash(V3_QUOTER, 0x3db0868d945e9304c9bc6a8b2181948109ea617647142f3c4083e14393496a28, "v3 quoter");
        _assertCodeHash(
            V4_POOL_MANAGER, 0xbd3881180b547f5fe817545743cfb4343e96b1bc6640dcd70c106b0066e95626, "v4 PoolManager"
        );
        _assertCodeHash(V4_QUOTER, 0xd707b1da8cb165e5ea35a3b4450d971eb562ec171e23492aa117036b78a868f6, "v4 quoter");
        _assertCodeHash(
            V4_STATE_VIEW, 0x7d9c591e0956fd89d98feb4ffcfe8bf1f7a62bd485edd979fa21d104b49878a6, "v4 StateView"
        );
        _assertCodeHash(
            V4_UNIVERSAL_ROUTER,
            0x2ce6aaaf9f4151f5e1cbf774668772f17f532ae11b15e9284fd0a072a8b0fbde,
            "v4 Universal Router"
        );

        assertEq(IAddressBinding(V2_ROUTER).factory(), V2_FACTORY, "v2 router factory drift");
        assertEq(IAddressBinding(V2_ROUTER).WETH(), WETH, "v2 router WETH drift");
        assertEq(IAddressBinding(V3_ROUTER).factory(), V3_FACTORY, "v3 router factory drift");
        assertEq(IAddressBinding(V3_ROUTER).WETH9(), WETH, "v3 router WETH drift");
        assertEq(IAddressBinding(V3_QUOTER).factory(), V3_FACTORY, "v3 quoter factory drift");
        assertEq(IAddressBinding(V3_QUOTER).WETH9(), WETH, "v3 quoter WETH drift");
        assertEq(IAddressBinding(V4_QUOTER).poolManager(), V4_POOL_MANAGER, "v4 quoter manager drift");
        assertEq(IAddressBinding(V4_STATE_VIEW).poolManager(), V4_POOL_MANAGER, "v4 state manager drift");
        assertEq(IAddressBinding(V4_UNIVERSAL_ROUTER).poolManager(), V4_POOL_MANAGER, "v4 router manager drift");
    }

    function _assertRouteIdentity(Route memory route) private view {
        _assertCodeHash(route.token, route.tokenCodeHash, "reward token");
        if (route.venue == Venue.V2) {
            _assertCodeHash(route.pool, route.poolCodeHash, "v2 pair");
            assertEq(IV2FactoryFork(V2_FACTORY).getPair(WETH, route.token), route.pool, "v2 pair drift");
            _assertPoolTokens(route.pool, route.token);
            (uint112 reserve0, uint112 reserve1,) = IV2PairFork(route.pool).getReserves();
            assertGt(reserve0, 0, "v2 reserve0 is zero");
            assertGt(reserve1, 0, "v2 reserve1 is zero");
            return;
        }
        if (route.venue == Venue.V3) {
            _assertCodeHash(route.pool, route.poolCodeHash, "v3 pool");
            assertEq(IV3FactoryFork(V3_FACTORY).getPool(WETH, route.token, route.fee), route.pool, "v3 pool drift");
            assertEq(IV3PoolFork(route.pool).fee(), route.fee, "v3 fee drift");
            assertGt(IV3PoolFork(route.pool).liquidity(), 0, "v3 liquidity is zero");
            _assertPoolTokens(route.pool, route.token);
            return;
        }

        ForkPoolKey memory key = _indexPoolKey();
        assertEq(keccak256(abi.encode(key)), INDEX_POOL_ID, "v4 PoolKey drift");
        _assertCodeHash(INDEX_HOOK, 0x6ea8a896887355efbff5e96475b5772a566bf2f2c64b6d9fb6478d1cd9aacde9, "Index hook");
        (uint160 sqrtPriceX96,,, uint24 lpFee) = IV4StateViewFork(V4_STATE_VIEW).getSlot0(INDEX_POOL_ID);
        assertGt(sqrtPriceX96, 0, "v4 pool is uninitialized");
        assertEq(lpFee, 10_000, "v4 LP fee drift");
        assertGt(IV4StateViewFork(V4_STATE_VIEW).getLiquidity(INDEX_POOL_ID), 0, "v4 liquidity is zero");
    }

    function _assertPoolTokens(address pool, address token) private view {
        address token0 = IV2PairFork(pool).token0();
        address token1 = IV2PairFork(pool).token1();
        bool correct = (token0 == WETH && token1 == token) || (token0 == token && token1 == WETH);
        assertTrue(correct && token0 != token1, "pool token identity drift");
    }

    function _buy(Route memory route) private returns (uint256 actualBought) {
        uint256 beforeBalance = IERC20Fork(route.token).balanceOf(address(this));
        if (route.venue == Venue.V2) {
            _approveExact(WETH, V2_ROUTER, INPUT_PER_ROUTE);
            address[] memory path = _path(WETH, route.token);
            uint256 quote = _v2Quote(INPUT_PER_ROUTE, path);
            IV2RouterFork(V2_ROUTER)
                .swapExactTokensForTokens(INPUT_PER_ROUTE, _minOut(quote), path, address(this), block.timestamp + 120);
            _approveExact(WETH, V2_ROUTER, 0);
        } else if (route.venue == Venue.V3) {
            uint256 quote = _v3Quote(WETH, route.token, route.fee, INPUT_PER_ROUTE);
            _approveExact(WETH, V3_ROUTER, INPUT_PER_ROUTE);
            _v3Swap(WETH, route.token, route.fee, INPUT_PER_ROUTE, _minOut(quote));
            _approveExact(WETH, V3_ROUTER, 0);
        } else {
            uint256 quote = _v4Quote(true, INPUT_PER_ROUTE);
            IWETHFork(WETH).withdraw(INPUT_PER_ROUTE);
            _v4Swap(true, INPUT_PER_ROUTE, _minOut(quote));
        }
        actualBought = IERC20Fork(route.token).balanceOf(address(this)) - beforeBalance;
    }

    function _pushExactPortion(DirectBatchPayout payout, address token, uint256 actualBought, uint256 cycleId)
        private
        returns (uint256 pushed)
    {
        uint256 each = actualBought / 100;
        assertGt(each, 0, "payout portion rounded to zero");
        pushed = each * 2;

        address[] memory recipients = new address[](2);
        recipients[0] = RECIPIENT_A;
        recipients[1] = RECIPIENT_B;
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = each;
        amounts[1] = each;

        uint256 beforeA = IERC20Fork(token).balanceOf(RECIPIENT_A);
        uint256 beforeB = IERC20Fork(token).balanceOf(RECIPIENT_B);
        _approveExact(token, address(payout), pushed);
        payout.pushBatch(cycleId, token, recipients, amounts);

        assertEq(IERC20Fork(token).balanceOf(RECIPIENT_A) - beforeA, each, "recipient A delta mismatch");
        assertEq(IERC20Fork(token).balanceOf(RECIPIENT_B) - beforeB, each, "recipient B delta mismatch");
        assertEq(IERC20Fork(token).allowance(address(this), address(payout)), 0, "payout allowance not consumed");
    }

    function _sell(Route memory route, uint256 amountIn) private {
        if (route.venue == Venue.V2) {
            address[] memory path = _path(route.token, WETH);
            uint256 v2Quote = _v2Quote(amountIn, path);
            uint256 wethBefore = IERC20Fork(WETH).balanceOf(address(this));
            _approveExact(route.token, V2_ROUTER, amountIn);
            IV2RouterFork(V2_ROUTER)
                .swapExactTokensForTokens(amountIn, _minOut(v2Quote), path, address(this), block.timestamp + 120);
            _approveExact(route.token, V2_ROUTER, 0);
            assertGt(IERC20Fork(WETH).balanceOf(address(this)) - wethBefore, 0, "v2 reverse route returned no WETH");
            return;
        }
        if (route.venue == Venue.V3) {
            uint256 v3Quote = _v3Quote(route.token, WETH, route.fee, amountIn);
            uint256 wethBefore = IERC20Fork(WETH).balanceOf(address(this));
            _approveExact(route.token, V3_ROUTER, amountIn);
            _v3Swap(route.token, WETH, route.fee, amountIn, _minOut(v3Quote));
            _approveExact(route.token, V3_ROUTER, 0);
            assertGt(IERC20Fork(WETH).balanceOf(address(this)) - wethBefore, 0, "v3 reverse route returned no WETH");
            return;
        }

        uint256 v4Quote = _v4Quote(false, amountIn);
        uint256 nativeBefore = address(this).balance;
        require(amountIn <= type(uint160).max, "v4 sell amount exceeds Permit2 bound");
        // Casting is safe because the bound is checked immediately above.
        // forge-lint: disable-next-line(unsafe-typecast)
        uint160 permit2Amount = uint160(amountIn);
        _approveExact(route.token, PERMIT2, amountIn);
        IPermit2Fork(PERMIT2)
            .approve(route.token, V4_UNIVERSAL_ROUTER, permit2Amount, uint48(block.timestamp + 1 hours));
        _v4Swap(false, amountIn, _minOut(v4Quote));
        IPermit2Fork(PERMIT2).approve(route.token, V4_UNIVERSAL_ROUTER, 0, uint48(block.timestamp));
        _approveExact(route.token, PERMIT2, 0);
        assertGt(address(this).balance - nativeBefore, 0, "v4 reverse route returned no native ETH");
    }

    function _v2Quote(uint256 amountIn, address[] memory path) private view returns (uint256 quote) {
        uint256[] memory amounts = IV2RouterFork(V2_ROUTER).getAmountsOut(amountIn, path);
        assertEq(amounts.length, 2, "v2 quote path length drift");
        assertEq(amounts[0], amountIn, "v2 quote input drift");
        quote = amounts[1];
        assertGt(quote, 0, "v2 quote is zero");
    }

    function _v3Quote(address tokenIn, address tokenOut, uint24 fee, uint256 amountIn) private returns (uint256 quote) {
        (quote,,,) = IV3QuoterFork(V3_QUOTER)
            .quoteExactInputSingle(
                IV3QuoterFork.QuoteExactInputSingleParams({
                tokenIn: tokenIn, tokenOut: tokenOut, amountIn: amountIn, fee: fee, sqrtPriceLimitX96: 0
            })
            );
        assertGt(quote, 0, "v3 quote is zero");
    }

    function _v3Swap(address tokenIn, address tokenOut, uint24 fee, uint256 amountIn, uint256 amountOutMinimum)
        private
    {
        IV3RouterFork.ExactInputSingleParams memory params = IV3RouterFork.ExactInputSingleParams({
            tokenIn: tokenIn,
            tokenOut: tokenOut,
            fee: fee,
            recipient: address(this),
            amountIn: amountIn,
            amountOutMinimum: amountOutMinimum,
            sqrtPriceLimitX96: 0
        });
        bytes[] memory calls = new bytes[](1);
        calls[0] = abi.encodeCall(IV3RouterFork.exactInputSingle, (params));
        IV3RouterFork(V3_ROUTER).multicall(block.timestamp + 120, calls);
    }

    function _v4Quote(bool zeroForOne, uint256 amountIn) private returns (uint256 quote) {
        require(amountIn <= type(uint128).max, "v4 quote input exceeds uint128");
        // Casting is safe because the bound is checked immediately above.
        // forge-lint: disable-next-line(unsafe-typecast)
        uint128 exactAmount = uint128(amountIn);
        (quote,) = IV4QuoterFork(V4_QUOTER)
            .quoteExactInputSingle(
                IV4QuoterFork.QuoteExactInputSingleParams({
                poolKey: _indexPoolKey(), zeroForOne: zeroForOne, exactAmount: exactAmount, hookData: bytes("")
            })
            );
        assertGt(quote, 0, "v4 quote is zero");
    }

    function _v4Swap(bool zeroForOne, uint256 amountIn, uint256 amountOutMinimum) private {
        require(amountIn <= type(uint128).max, "v4 input exceeds uint128");
        require(amountOutMinimum <= type(uint128).max, "v4 minimum output exceeds uint128");
        // Casts are safe because both bounds are checked immediately above.
        // forge-lint: disable-next-line(unsafe-typecast)
        uint128 amountIn128 = uint128(amountIn);
        // forge-lint: disable-next-line(unsafe-typecast)
        uint128 amountOutMinimum128 = uint128(amountOutMinimum);
        address inputCurrency = zeroForOne ? address(0) : INDEX_TOKEN;
        address outputCurrency = zeroForOne ? INDEX_TOKEN : address(0);
        V4ExactInputSingleParams memory params = V4ExactInputSingleParams({
            poolKey: _indexPoolKey(),
            zeroForOne: zeroForOne,
            amountIn: amountIn128,
            amountOutMinimum: amountOutMinimum128,
            minHopPriceX36: amountOutMinimum * 1e36 / amountIn,
            hookData: bytes("")
        });

        bytes[] memory actionParams = new bytes[](3);
        actionParams[0] = abi.encode(params);
        actionParams[1] = abi.encode(inputCurrency, amountIn);
        actionParams[2] = abi.encode(outputCurrency, amountOutMinimum);

        bytes[] memory inputs = new bytes[](1);
        inputs[0] = abi.encode(V4_ACTIONS, actionParams);
        IUniversalRouterFork(V4_UNIVERSAL_ROUTER).execute{value: zeroForOne ? amountIn : 0}(
            V4_SWAP_COMMAND, inputs, block.timestamp + 120
        );
    }

    function _approveExact(address token, address spender, uint256 amount) private {
        bool success = IERC20Fork(token).approve(spender, amount);
        assertTrue(success, "ERC20 approval failed");
        assertEq(IERC20Fork(token).allowance(address(this), spender), amount, "approval amount drift");
    }

    function _minOut(uint256 quote) private pure returns (uint256) {
        return quote * (BPS - SLIPPAGE_BPS) / BPS;
    }

    function _path(address tokenIn, address tokenOut) private pure returns (address[] memory path) {
        path = new address[](2);
        path[0] = tokenIn;
        path[1] = tokenOut;
    }

    function _indexPoolKey() private pure returns (ForkPoolKey memory) {
        return
            ForkPoolKey({
                currency0: address(0), currency1: INDEX_TOKEN, fee: 10_000, tickSpacing: 200, hooks: INDEX_HOOK
            });
    }

    function _assertCodeHash(address target, bytes32 expected, string memory label) private view {
        assertGt(target.code.length, 0, string.concat(label, " has no runtime code"));
        assertEq(target.codehash, expected, string.concat(label, " codehash drift"));
    }

    function _routes() private pure returns (Route[10] memory routes) {
        routes[0] = Route({
            token: 0x020bfC650A365f8BB26819deAAbF3E21291018b4,
            venue: Venue.V3,
            pool: 0xd42A491087a15E5afd51FEb3606066Cc152d2b09,
            fee: 3_000,
            tokenCodeHash: 0x725781ccca82a0bf9b1f8920b2fe58ea1e4facf46d0db9f50226d6409de890fe,
            poolCodeHash: 0x4b535b6f1b07cd80f7c9a8259b0856d8d832896b7fd3b11e32b9f89dafe5a3cf
        });
        routes[1] = Route({
            token: 0x0339f5459FC690aC85F1782e15782A151b4A9E1b,
            venue: Venue.V3,
            pool: 0x9501A20Bedb8beA0798FE5D4c411f5e270965D49,
            fee: 10_000,
            tokenCodeHash: 0x676db0b154616a92933def06fac758254ca20a84a565cab63d9ec7f804893d26,
            poolCodeHash: 0x8fd52636000823ec7c2a090b7ab23604099ebe615c3bd6e6e9cb5d89110f62bc
        });
        routes[2] = Route({
            token: 0x8e62F281f282686fCa6dCB39288069a93fC23F1c,
            venue: Venue.V2,
            pool: 0x451c0DA3b774045a822A129eeDcc5C667DcbfDD8,
            fee: 0,
            tokenCodeHash: 0xba2d135594e55c0ab5210269180ef53c680d01c95ef0366ba474d90224b8abcc,
            poolCodeHash: 0x5b83bdbcc56b2e630f2807bbadd2b0c21619108066b92a58de081261089e9ce5
        });
        routes[3] = Route({
            token: 0x01637b14B7378B99dE75A64d50656d98488D9a4d,
            venue: Venue.V3,
            pool: 0xFE331fD29b54bCE09D52988FA691e3B18B0A4081,
            fee: 10_000,
            tokenCodeHash: 0x718a4f479ba8f9c463f50a489dfa986462ae04f11f0e0bcae5f352d1fe9f173c,
            poolCodeHash: 0xe6cdd16efcee7bb14009edab3e568965653c17dc182269c757c4396d096a5bd4
        });
        routes[4] = Route({
            token: INDEX_TOKEN,
            venue: Venue.V4,
            pool: address(0),
            fee: 10_000,
            tokenCodeHash: 0x4ee19c3a5cda0991509f65faa494c490942df5f19fc79659306a125c15b41d84,
            poolCodeHash: bytes32(0)
        });
        routes[5] = Route({
            token: 0x7e86381A763F0Ecca2bDF27C54eAC403ddD48123,
            venue: Venue.V3,
            pool: 0x90c8C09dD4A6Bf3b0A2DCF179c72a2C8C6e09FeE,
            fee: 10_000,
            tokenCodeHash: 0x1c31c6c643f56f1eca4a33dc7132d710454293602e5bf47c0f845427cbf2a0a6,
            poolCodeHash: 0x3e6cf31c4ae7099b898b9b787465ecbdcc2b1310dcc3454caad88cdf038ab35b
        });
        routes[6] = Route({
            token: 0x45242320DBB855EeA8Fd36804C6487E10E97FCF9,
            venue: Venue.V3,
            pool: 0x237609918F330ADD285b8bC5f8f2922283D1C4C5,
            fee: 10_000,
            tokenCodeHash: 0xf680430391b4ba785aa712118ba59d26166adc3fe06cce93e374bcf059438994,
            poolCodeHash: 0x9b98726382f028f694ba15f1cc769f840133290d438b34551f3f568219ab2948
        });
        routes[7] = Route({
            token: 0x6E47d95928CB39b5E51bE425Aab2A5190418E943,
            venue: Venue.V3,
            pool: 0xE39078FC024188927e10B26D91E4720A600fbA85,
            fee: 10_000,
            tokenCodeHash: 0xd43a79dac1d5aa43b24e649d0c49fa43a10baecc078c4c559a1f06a88708685f,
            poolCodeHash: 0xbf5d3e8924403acb54a7692c037cf65f6919d0c4e8c096ed182b2be477d3cc27
        });
        routes[8] = Route({
            token: 0xfB1bcB6817F7b8fA86896D3253b16aEB7Bd6A5A8,
            venue: Venue.V3,
            pool: 0x191AE9cDe295b1A568164a078bCD8Ce8D338FE6d,
            fee: 10_000,
            tokenCodeHash: 0x75a36a1bbf02811d743651c4f45ae7ed17087c13693d4b9f79de6ac2fbc2b653,
            poolCodeHash: 0x02a47e281cafcc04399a8a1709efa53ea530fe01cf66ac3a84a46eb9aad16d05
        });
        routes[9] = Route({
            token: 0xD7321801CAae694090694Ff55A9323139F043B88,
            venue: Venue.V3,
            pool: 0x588b0785f50063260003B7790C42f1eF74902746,
            fee: 10_000,
            tokenCodeHash: 0xba58e03f943d3f67997c9e4623880836b57a04fac6cdef039c8750b451be7ac0,
            poolCodeHash: 0x77c81972b2f40568bc06f92e3ad673a833f1c3eb27369740b54d55361f1c3ca4
        });
    }
}
