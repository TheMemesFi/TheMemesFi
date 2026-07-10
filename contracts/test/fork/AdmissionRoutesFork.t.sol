// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

interface IAdmissionWETH is IERC20 {
    function withdraw(uint256 amount) external;
}

interface IAdmissionV2Factory {
    function getPair(address tokenA, address tokenB) external view returns (address);
}

interface IAdmissionV3Factory {
    function getPool(address tokenA, address tokenB, uint24 fee) external view returns (address);
}

interface IAdmissionPool {
    function token0() external view returns (address);
    function token1() external view returns (address);
}

interface IAdmissionV2Router {
    function swapExactETHForTokens(uint256, address[] calldata, address, uint256)
        external
        payable
        returns (uint256[] memory);

    function swapExactTokensForTokens(uint256, uint256, address[] calldata, address, uint256)
        external
        returns (uint256[] memory);
}

interface IAdmissionV3Router {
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

/// @notice Same-run, clean-worktree fork replay used by the admission scanner.
/// @dev The scanner supplies the exact block/hash and archives Forge JSON. No
/// transaction is ever broadcast; every swap executes only in the local fork.
contract AdmissionRoutesForkTest is Test {
    uint256 internal constant CHAIN_ID = 4663;
    uint256 internal constant PROBE_ETH = 0.01 ether;
    uint24 internal constant V3_FEE = 10_000;

    address internal constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;
    address internal constant V2_ROUTER = 0x89e5DB8B5aA49aA85AC63f691524311AEB649eba;
    address internal constant V2_FACTORY = 0x8bcEaA40B9AcdfAedF85AdF4FF01F5Ad6517937f;
    address internal constant V3_ROUTER = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address internal constant V3_FACTORY = 0x1f7d7550B1b028f7571E69A784071F0205FD2EfA;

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

    address internal constant RECEIVER = address(0xBEEF);

    bool internal enabled;
    uint256 internal maximumLossBps;

    function setUp() public {
        enabled = vm.envOr("RUN_ADMISSION_FORK", false);
        if (!enabled) return;
        uint256 snapshotBlock = vm.envUint("ADMISSION_BLOCK");
        bytes32 snapshotHash = vm.envBytes32("ADMISSION_BLOCK_HASH");
        uint256 evmBlockNumber = vm.envUint("ADMISSION_EVM_BLOCK_NUMBER");
        maximumLossBps = vm.envUint("MAXIMUM_ROUNDTRIP_LOSS_BPS");
        require(maximumLossBps < 10_000, "invalid loss policy");
        vm.createSelectFork(vm.envString("FORK_URL"), snapshotBlock);
        assertEq(vm.getChainId(), CHAIN_ID, "wrong chain");
        assertEq(block.number, snapshotBlock, "wrong snapshot block");
        vm.roll(snapshotBlock + 1);
        assertEq(blockhash(snapshotBlock), snapshotHash, "snapshot block reorged");
        vm.roll(evmBlockNumber);
        assertEq(block.number, evmBlockNumber, "wrong Robinhood EVM block.number");
        vm.deal(address(this), 1 ether);
        vm.deal(RECEIVER, 1 ether);
    }

    receive() external payable {}

    function testAdmission_CASHCAT() public {
        _requireEnabled();
        _roundtripV3(CASHCAT, CASHCAT_POOL);
    }

    function testAdmission_DIH() public {
        _requireEnabled();
        _roundtripV3(DIH, DIH_POOL);
    }

    function testAdmission_ARROW() public {
        _requireEnabled();
        _roundtripV2(ARROW, ARROW_POOL);
    }

    function testAdmission_MARIAN() public {
        _requireEnabled();
        _roundtripV3(MARIAN, MARIAN_POOL);
    }

    function testAdmission_4663() public {
        _requireEnabled();
        _roundtripV3(TOKEN_4663, TOKEN_4663_POOL);
    }

    function _roundtripV3(address token, address pool) internal {
        _assertPair(pool, token);
        assertEq(IAdmissionV3Factory(V3_FACTORY).getPool(token, WETH, V3_FEE), pool, "v3 route drift");
        uint256 bought = IAdmissionV3Router(V3_ROUTER).exactInputSingle{value: PROBE_ETH}(
            IAdmissionV3Router.ExactInputSingleParams({
                tokenIn: WETH,
                tokenOut: token,
                fee: V3_FEE,
                recipient: address(this),
                amountIn: PROBE_ETH,
                amountOutMinimum: 1,
                sqrtPriceLimitX96: 0
            })
        );
        assertGt(bought, 0, "buy returned zero");
        _transferAndApprove(token, bought, V3_ROUTER);
        uint256 beforeWeth = IERC20(WETH).balanceOf(RECEIVER);
        vm.prank(RECEIVER);
        uint256 sold = IAdmissionV3Router(V3_ROUTER)
            .exactInputSingle(
                IAdmissionV3Router.ExactInputSingleParams({
                tokenIn: token,
                tokenOut: WETH,
                fee: V3_FEE,
                recipient: RECEIVER,
                amountIn: bought,
                amountOutMinimum: 1,
                sqrtPriceLimitX96: 0
            })
            );
        uint256 output = IERC20(WETH).balanceOf(RECEIVER) - beforeWeth;
        assertEq(output, sold, "sell output mismatch");
        _assertOutputAndUnwrap(output);
    }

    function _roundtripV2(address token, address pool) internal {
        _assertPair(pool, token);
        assertEq(IAdmissionV2Factory(V2_FACTORY).getPair(token, WETH), pool, "v2 route drift");
        address[] memory path = new address[](2);
        path[0] = WETH;
        path[1] = token;
        uint256[] memory boughtAmounts = IAdmissionV2Router(V2_ROUTER).swapExactETHForTokens{value: PROBE_ETH}(
            1, path, address(this), block.timestamp
        );
        uint256 bought = boughtAmounts[1];
        assertGt(bought, 0, "buy returned zero");
        _transferAndApprove(token, bought, V2_ROUTER);
        path[0] = token;
        path[1] = WETH;
        uint256 beforeWeth = IERC20(WETH).balanceOf(RECEIVER);
        vm.prank(RECEIVER);
        uint256[] memory soldAmounts =
            IAdmissionV2Router(V2_ROUTER).swapExactTokensForTokens(bought, 1, path, RECEIVER, block.timestamp);
        uint256 output = IERC20(WETH).balanceOf(RECEIVER) - beforeWeth;
        assertEq(output, soldAmounts[1], "sell output mismatch");
        _assertOutputAndUnwrap(output);
    }

    function _transferAndApprove(address token, uint256 amount, address router) internal {
        uint256 beforeReceiver = IERC20(token).balanceOf(RECEIVER);
        assertTrue(IERC20(token).transfer(RECEIVER, amount), "transfer returned false");
        assertEq(IERC20(token).balanceOf(RECEIVER) - beforeReceiver, amount, "transfer tax or cap");
        vm.prank(RECEIVER);
        assertTrue(IERC20(token).approve(router, amount), "approve returned false");
    }

    function _assertOutputAndUnwrap(uint256 output) internal {
        assertGt(output, 0, "roundtrip returned zero");
        uint256 lossBps = output >= PROBE_ETH ? 0 : (PROBE_ETH - output) * 10_000 / PROBE_ETH;
        assertLe(lossBps, maximumLossBps, "roundtrip loss exceeded policy");
        uint256 beforeEth = RECEIVER.balance;
        vm.prank(RECEIVER);
        IAdmissionWETH(WETH).withdraw(output);
        assertEq(RECEIVER.balance, beforeEth + output, "native output missing");
        emit log_named_uint("native input wei", PROBE_ETH);
        emit log_named_uint("native output wei", output);
    }

    function _assertPair(address pool, address token) internal view {
        address token0 = IAdmissionPool(pool).token0();
        address token1 = IAdmissionPool(pool).token1();
        assertTrue((token0 == token && token1 == WETH) || (token0 == WETH && token1 == token), "pair drift");
    }

    function _requireEnabled() internal {
        if (!enabled) vm.skip(true);
    }
}
