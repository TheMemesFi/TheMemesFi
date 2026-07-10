// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

interface IWETH is IERC20 {
    function withdraw(uint256 amount) external;
}

interface IERC20Metadata is IERC20 {
    function decimals() external view returns (uint8);
}

interface IV2Factory {
    function getPair(address tokenA, address tokenB) external view returns (address pair);
}

interface IV3Factory {
    function getPool(address tokenA, address tokenB, uint24 fee) external view returns (address pool);
}

interface IPinnedPool {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function factory() external view returns (address);
}

interface IPinnedV3Pool is IPinnedPool {
    function fee() external view returns (uint24);
}

interface IV2Router {
    function factory() external view returns (address);
    function WETH() external view returns (address);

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

interface IV3Router {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    function factory() external view returns (address);
    function WETH9() external view returns (address);
    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 amountOut);
}

/// @notice Exact, block-pinned route proof for the immutable five-token Phase-0 basket.
/// @dev Every test buys from native ETH, transfers through an independent address, sells
///      back to WETH and unwraps to native ETH. Nothing is broadcast to Mainnet.
contract BasketRoutesForkTest is Test {
    uint256 internal constant CHAIN_ID = 4663;
    uint256 internal constant SNAPSHOT_BLOCK = 5_782_662;
    bytes32 internal constant SNAPSHOT_HASH = 0xefb5235a3755699a919912888cf1541461fe131079ccdbc722e9bb5ac3cbdf52;
    uint256 internal constant PROBE_ETH = 0.01 ether;
    uint24 internal constant V3_FEE = 10_000;
    uint256 internal constant MAX_V3_LOSS_BPS = 250;
    uint256 internal constant MAX_V2_LOSS_BPS = 100;

    address internal constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;
    address internal constant V2_ROUTER = 0x89e5DB8B5aA49aA85AC63f691524311AEB649eba;
    address internal constant V2_FACTORY = 0x8bcEaA40B9AcdfAedF85AdF4FF01F5Ad6517937f;
    address internal constant V3_ROUTER = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address internal constant V3_FACTORY = 0x1f7d7550B1b028f7571E69A784071F0205FD2EfA;

    address internal constant V4_POOL_MANAGER = 0x8366a39CC670B4001A1121B8F6A443A643e40951;
    address internal constant V4_POSITION_MANAGER = 0x58daec3116aae6D93017bAAea7749052E8a04fA7;
    address internal constant V4_QUOTER = 0x8Dc178eFB8111BB0973Dd9d722ebeFF267c98F94;
    address internal constant V4_STATE_VIEW = 0xF3334192D15450CdD385c8B70e03f9A6bD9E673b;
    address internal constant UNIVERSAL_ROUTER = 0x8876789976dEcBfCbBbe364623C63652db8C0904;
    address internal constant PERMIT2 = 0x000000000022D473030F116dDEE9F6B43aC78BA3;

    address internal constant CASHCAT = 0x020bfC650A365f8BB26819deAAbF3E21291018b4;
    address internal constant DIH = 0x17bb0C898254406b1Ea2e8E99B0C263e26c9E4a4;
    address internal constant ARROW = 0xf2915d1e3C1B0c769d0c756Ec43F1c1f6c99cD03;
    address internal constant MARIAN = 0x01637b14B7378B99dE75A64d50656d98488D9a4d;
    address internal constant TOKEN_4663 = 0xd4052415613B34Af236024B895574c467f65b6dD;

    address internal constant CASHCAT_POOL = 0xA70fc67C9F69da90B63a0e4C05D229954574E313;
    address internal constant DIH_POOL = 0x21c37681013d088789C6AeD0C0a665cc7b7C1BfB;
    address internal constant ARROW_POOL = 0xE40d98D88038e0B844f844dce6Ae3c79ec01ec53;
    address internal constant MARIAN_POOL = 0xFE331fD29b54bCE09D52988FA691e3B18B0A4081;
    address internal constant TOKEN_4663_POOL = 0xA427ad72dB4227910805162fFAe9D9b0c87BD1b5;

    address internal constant TRANSFER_RECEIVER = address(0xBEEF);

    bool internal forkEnabled;
    string internal forkUrl;

    function setUp() public {
        forkEnabled = vm.envOr("RUN_FORK", false);
        if (!forkEnabled) return;

        forkUrl = vm.envOr("FORK_URL", string("https://rpc.mainnet.chain.robinhood.com"));
        vm.createSelectFork(forkUrl, SNAPSHOT_BLOCK);
        assertEq(vm.getChainId(), CHAIN_ID, "wrong chain");
        assertEq(block.number, SNAPSHOT_BLOCK, "wrong snapshot block");
        vm.roll(SNAPSHOT_BLOCK + 1);
        assertEq(blockhash(SNAPSHOT_BLOCK), SNAPSHOT_HASH, "snapshot block reorged");
        vm.deal(address(this), 1 ether);
        vm.deal(TRANSFER_RECEIVER, 1 ether);

        assertEq(IV2Router(V2_ROUTER).factory(), V2_FACTORY, "v2 router factory drift");
        assertEq(IV2Router(V2_ROUTER).WETH(), WETH, "v2 router WETH drift");
        assertEq(IV3Router(V3_ROUTER).factory(), V3_FACTORY, "v3 router factory drift");
        assertEq(IV3Router(V3_ROUTER).WETH9(), WETH, "v3 router WETH drift");

        assertEq(
            WETH.codehash, 0x5706be52f64875fee65a2cec0d80e47a23d8793cbe85d214b48445e2d05f5353, "WETH codehash drift"
        );
        assertEq(
            V2_ROUTER.codehash,
            0xbd55ea26b2f8d42a8ff151511cef92a326a9817686899fe96a8a8f81ee7fc55e,
            "v2 router codehash drift"
        );
        assertEq(
            V2_FACTORY.codehash,
            0xbab145d02e7005f0d84c6c1639d39b799b0ea16df99ebbdaf5a14d9da820b4e0,
            "v2 factory codehash drift"
        );
        assertEq(
            V3_ROUTER.codehash,
            0x6f36c378e272c6324c48f045182bcb54bd8ad654cf9ebd42e8893d52c4cb25dc,
            "v3 router codehash drift"
        );
        assertEq(
            V3_FACTORY.codehash,
            0xec72b1abd1f2faee020cfea9c646bd8994f9fb389054f6e574f103a895091739,
            "v3 factory codehash drift"
        );
        assertEq(
            V4_POOL_MANAGER.codehash,
            0xbd3881180b547f5fe817545743cfb4343e96b1bc6640dcd70c106b0066e95626,
            "v4 PoolManager codehash drift"
        );
        assertEq(
            V4_POSITION_MANAGER.codehash,
            0xc873e135dc9aaec88489cfbad146b4cb49d6a32e0d80326377784b7ba17670b2,
            "v4 PositionManager codehash drift"
        );
        assertEq(
            V4_QUOTER.codehash,
            0xd707b1da8cb165e5ea35a3b4450d971eb562ec171e23492aa117036b78a868f6,
            "v4 Quoter codehash drift"
        );
        assertEq(
            V4_STATE_VIEW.codehash,
            0x7d9c591e0956fd89d98feb4ffcfe8bf1f7a62bd485edd979fa21d104b49878a6,
            "v4 StateView codehash drift"
        );
        assertEq(
            UNIVERSAL_ROUTER.codehash,
            0x2ce6aaaf9f4151f5e1cbf774668772f17f532ae11b15e9284fd0a072a8b0fbde,
            "UniversalRouter codehash drift"
        );
        assertEq(
            PERMIT2.codehash,
            0x5208783f52488f7d3493e5e38311ab707c1d75457fe472a19b0b4d57d66a7fca,
            "Permit2 codehash drift"
        );
    }

    receive() external payable {}

    function test_CASHCAT_v3RoundtripAtPinnedBlock() public {
        _requireFork();
        uint256 wethOut = _roundtripV3(
            CASHCAT,
            CASHCAT_POOL,
            0x725781ccca82a0bf9b1f8920b2fe58ea1e4facf46d0db9f50226d6409de890fe,
            0xf54b18fdd4021731542b67112c0f0e745ca7ed610df17dae69a13b06dddf92f8,
            1_000_000_000e18
        );
        assertApproxEqAbs(wethOut, 9_801_000_231_403_938, 10, "CASHCAT pinned output drift");
    }

    function test_DIH_v3RoundtripAtPinnedBlock() public {
        _requireFork();
        uint256 wethOut = _roundtripV3(
            DIH,
            DIH_POOL,
            0xb545320cf7879a16b93d9c367a381d13e23be9d13d13972a109a3c03a880122e,
            0xee5880e0485c109dc1c072e9af9b8e2a2404a3bdf3c8662e47cb40c06cb64e9c,
            1_000_000_000e18
        );
        assertApproxEqAbs(wethOut, 9_801_007_940_741_889, 10, "DIH pinned output drift");
    }

    function test_ARROW_v2RoundtripAtPinnedBlock() public {
        _requireFork();
        uint256 wethOut = _roundtripV2(
            ARROW,
            ARROW_POOL,
            0x55184cb80614401de6097e224e56f4c60f896ae49d5feea9fcbd6aafcc2ab494,
            0x5b83bdbcc56b2e630f2807bbadd2b0c21619108066b92a58de081261089e9ce5,
            10_000_000e18
        );
        assertApproxEqAbs(wethOut, 9_940_097_924_776_841, 10, "ARROW pinned output drift");
    }

    function test_MARIAN_v3RoundtripAtPinnedBlock() public {
        _requireFork();
        uint256 wethOut = _roundtripV3(
            MARIAN,
            MARIAN_POOL,
            0x718a4f479ba8f9c463f50a489dfa986462ae04f11f0e0bcae5f352d1fe9f173c,
            0xe6cdd16efcee7bb14009edab3e568965653c17dc182269c757c4396d096a5bd4,
            1_000_000_000e18
        );
        assertApproxEqAbs(wethOut, 9_801_017_384_338_699, 10, "MARIAN pinned output drift");
    }

    function test_4663_v3RoundtripAtPinnedBlock() public {
        _requireFork();
        uint256 wethOut = _roundtripV3(
            TOKEN_4663,
            TOKEN_4663_POOL,
            0x3695ef90d7983f5f386c5d4a1c2a0612a249542cd97fac60d900a80668c534dd,
            0xc7f469505cec278e701871c92857b6b7aa39e5424146b7ab5c3337a7fd29f612,
            1_000_000_000e18
        );
        assertApproxEqAbs(wethOut, 9_801_024_453_589_118, 10, "4663 pinned output drift");
    }

    function _roundtripV3(
        address token,
        address pool,
        bytes32 tokenCodehash,
        bytes32 poolCodehash,
        uint256 expectedTotalSupply
    ) internal returns (uint256 wethOut) {
        _assertV3Route(token, pool, tokenCodehash, poolCodehash, expectedTotalSupply);

        uint256 tokenBefore = IERC20(token).balanceOf(address(this));
        uint256 bought = IV3Router(V3_ROUTER).exactInputSingle{value: PROBE_ETH}(
            IV3Router.ExactInputSingleParams({
                tokenIn: WETH,
                tokenOut: token,
                fee: V3_FEE,
                recipient: address(this),
                amountIn: PROBE_ETH,
                amountOutMinimum: 1,
                sqrtPriceLimitX96: 0
            })
        );
        assertGt(bought, 0, "v3 buy returned zero");
        assertEq(IERC20(token).balanceOf(address(this)) - tokenBefore, bought, "v3 buy output mismatch");

        _transferAndApprove(token, bought, V3_ROUTER);
        uint256 wethBefore = IERC20(WETH).balanceOf(TRANSFER_RECEIVER);
        vm.prank(TRANSFER_RECEIVER);
        uint256 sold = IV3Router(V3_ROUTER)
            .exactInputSingle(
                IV3Router.ExactInputSingleParams({
                tokenIn: token,
                tokenOut: WETH,
                fee: V3_FEE,
                recipient: TRANSFER_RECEIVER,
                amountIn: bought,
                amountOutMinimum: 1,
                sqrtPriceLimitX96: 0
            })
            );
        wethOut = IERC20(WETH).balanceOf(TRANSFER_RECEIVER) - wethBefore;
        assertEq(wethOut, sold, "v3 sell output mismatch");
        _assertLossAndUnwrap(wethOut, MAX_V3_LOSS_BPS);
    }

    function _roundtripV2(
        address token,
        address pool,
        bytes32 tokenCodehash,
        bytes32 poolCodehash,
        uint256 expectedTotalSupply
    ) internal returns (uint256 wethOut) {
        _assertV2Route(token, pool, tokenCodehash, poolCodehash, expectedTotalSupply);
        address[] memory buyPath = new address[](2);
        buyPath[0] = WETH;
        buyPath[1] = token;
        uint256[] memory boughtAmounts =
            IV2Router(V2_ROUTER).swapExactETHForTokens{value: PROBE_ETH}(1, buyPath, address(this), block.timestamp);
        uint256 bought = boughtAmounts[1];
        assertGt(bought, 0, "v2 buy returned zero");
        assertEq(IERC20(token).balanceOf(address(this)), bought, "v2 buy output mismatch");

        _transferAndApprove(token, bought, V2_ROUTER);
        address[] memory sellPath = new address[](2);
        sellPath[0] = token;
        sellPath[1] = WETH;
        uint256 wethBefore = IERC20(WETH).balanceOf(TRANSFER_RECEIVER);
        vm.prank(TRANSFER_RECEIVER);
        uint256[] memory soldAmounts =
            IV2Router(V2_ROUTER).swapExactTokensForTokens(bought, 1, sellPath, TRANSFER_RECEIVER, block.timestamp);
        wethOut = IERC20(WETH).balanceOf(TRANSFER_RECEIVER) - wethBefore;
        assertEq(wethOut, soldAmounts[1], "v2 sell output mismatch");
        _assertLossAndUnwrap(wethOut, MAX_V2_LOSS_BPS);
    }

    function _transferAndApprove(address token, uint256 amount, address router) internal {
        assertTrue(IERC20(token).transfer(TRANSFER_RECEIVER, amount), "token transfer returned false");
        assertEq(IERC20(token).balanceOf(TRANSFER_RECEIVER), amount, "second address received a transfer tax");
        vm.prank(TRANSFER_RECEIVER);
        assertTrue(IERC20(token).approve(router, amount), "token approval returned false");
    }

    function _assertLossAndUnwrap(uint256 wethOut, uint256 maximumLossBps) internal {
        assertGt(wethOut, 0, "roundtrip returned zero");
        assertLe((PROBE_ETH - wethOut) * 10_000 / PROBE_ETH, maximumLossBps, "roundtrip loss exceeded gate");

        uint256 ethBefore = TRANSFER_RECEIVER.balance;
        vm.prank(TRANSFER_RECEIVER);
        IWETH(WETH).withdraw(wethOut);
        assertEq(IERC20(WETH).balanceOf(TRANSFER_RECEIVER), 0, "WETH did not unwrap completely");
        assertEq(TRANSFER_RECEIVER.balance, ethBefore + wethOut, "native ETH did not reach second address");
        emit log_named_uint("native ETH returned", wethOut);
    }

    function _assertV3Route(
        address token,
        address pool,
        bytes32 tokenCodehash,
        bytes32 poolCodehash,
        uint256 expectedTotalSupply
    ) internal view {
        _assertTokenMetadata(token, tokenCodehash, expectedTotalSupply);
        assertEq(pool.codehash, poolCodehash, "pool codehash drift");
        assertEq(IV3Factory(V3_FACTORY).getPool(token, WETH, V3_FEE), pool, "v3 factory route drift");
        assertEq(IPinnedPool(pool).factory(), V3_FACTORY, "v3 pool factory drift");
        assertEq(IPinnedV3Pool(pool).fee(), V3_FEE, "v3 pool fee drift");
        _assertPair(pool, token);
    }

    function _assertV2Route(
        address token,
        address pool,
        bytes32 tokenCodehash,
        bytes32 poolCodehash,
        uint256 expectedTotalSupply
    ) internal view {
        _assertTokenMetadata(token, tokenCodehash, expectedTotalSupply);
        assertEq(pool.codehash, poolCodehash, "pool codehash drift");
        assertEq(IV2Factory(V2_FACTORY).getPair(token, WETH), pool, "v2 factory route drift");
        assertEq(IPinnedPool(pool).factory(), V2_FACTORY, "v2 pool factory drift");
        _assertPair(pool, token);
    }

    function _assertTokenMetadata(address token, bytes32 tokenCodehash, uint256 expectedTotalSupply) internal view {
        assertEq(token.codehash, tokenCodehash, "token codehash drift");
        assertEq(IERC20Metadata(token).decimals(), 18, "token decimals drift");
        assertEq(IERC20(token).totalSupply(), expectedTotalSupply, "token supply drift");
    }

    function _assertPair(address pool, address token) internal view {
        address token0 = IPinnedPool(pool).token0();
        address token1 = IPinnedPool(pool).token1();
        assertTrue((token0 == token && token1 == WETH) || (token0 == WETH && token1 == token), "pool pair drift");
    }

    function _requireFork() internal {
        if (!forkEnabled) vm.skip(true);
    }
}
