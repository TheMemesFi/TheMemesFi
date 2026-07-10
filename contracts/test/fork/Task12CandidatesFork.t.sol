// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

interface ITask12WETH is IERC20 {
    function withdraw(uint256 amount) external;
}

interface ITask12V3Factory {
    function getPool(address tokenA, address tokenB, uint24 fee) external view returns (address);
}

interface ITask12V3Pool {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function factory() external view returns (address);
    function fee() external view returns (uint24);
}

interface ITask12V3Router {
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

interface ITask12PositionManager {
    function ownerOf(uint256 tokenId) external view returns (address);

    function positions(uint256 tokenId)
        external
        view
        returns (
            uint96 nonce,
            address operator,
            address token0,
            address token1,
            uint24 fee,
            int24 tickLower,
            int24 tickUpper,
            uint128 liquidity,
            uint256 feeGrowthInside0LastX128,
            uint256 feeGrowthInside1LastX128,
            uint128 tokensOwed0,
            uint128 tokensOwed1
        );
}

/// @notice Block-pinned candidate evidence only; this does not select or mutate the Phase-0 basket.
/// @dev Each case proves exact code, pool identity, live NFT custody and a buy-transfer-sell-unwrapped-ETH roundtrip.
contract Task12CandidatesForkTest is Test {
    uint256 internal constant CHAIN_ID = 4663;
    uint256 internal constant SNAPSHOT_BLOCK = 5_932_200;
    bytes32 internal constant SNAPSHOT_HASH = 0xd3a43419f31742193d5f87cd0cda5d391491a360ea82e025867581c268e839e7;
    uint256 internal constant EVM_BLOCK_NUMBER = 25_500_965;
    uint256 internal constant PROBE_ETH = 0.01 ether;
    uint256 internal constant MAX_LOSS_BPS = 250;
    uint24 internal constant V3_FEE = 10_000;

    address internal constant WETH = 0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73;
    address internal constant V3_ROUTER = 0xCaf681a66D020601342297493863E78C959E5cb2;
    address internal constant V3_FACTORY = 0x1f7d7550B1b028f7571E69A784071F0205FD2EfA;
    address internal constant POSITION_MANAGER = 0x73991a25C818Bf1f1128dEAaB1492D45638DE0D3;
    address internal constant NOXA_LOCKER = 0x7F03effbd7ceB22A3f80Dd468f67eF27826acD85;
    address internal constant MARIAN_LOCKER = 0x5BD90376975D7BbbD73EceF1D127955C0aF4931C;
    address internal constant RECEIVER = address(0xBEEF);

    bool internal enabled;

    struct Candidate {
        address token;
        address pool;
        bytes32 tokenCodehash;
        bytes32 poolCodehash;
        uint256 positionId;
        address locker;
        uint256 expectedOutputWei;
    }

    function setUp() public {
        enabled = vm.envOr("RUN_TASK12_FORK", false);
        if (!enabled) return;
        vm.createSelectFork(vm.envOr("FORK_URL", string("https://rpc.mainnet.chain.robinhood.com")), SNAPSHOT_BLOCK);
        assertEq(vm.getChainId(), CHAIN_ID, "wrong chain");
        assertEq(block.number, SNAPSHOT_BLOCK, "wrong snapshot block");
        vm.roll(SNAPSHOT_BLOCK + 1);
        assertEq(blockhash(SNAPSHOT_BLOCK), SNAPSHOT_HASH, "snapshot block reorged");
        vm.roll(EVM_BLOCK_NUMBER);
        vm.deal(address(this), 1 ether);
        vm.deal(RECEIVER, 1 ether);
        assertEq(WETH.codehash, 0x5706be52f64875fee65a2cec0d80e47a23d8793cbe85d214b48445e2d05f5353);
        assertEq(V3_ROUTER.codehash, 0x6f36c378e272c6324c48f045182bcb54bd8ad654cf9ebd42e8893d52c4cb25dc);
        assertEq(V3_FACTORY.codehash, 0xec72b1abd1f2faee020cfea9c646bd8994f9fb389054f6e574f103a895091739);
        assertEq(POSITION_MANAGER.codehash, 0x0a493d1af3d0f25fed8efa205244ebee14114267a08647fc38c515c7cd6ead4f);
        assertEq(NOXA_LOCKER.codehash, 0x1cb00fd9946bc7db326a141b737c2e42262091c00025913c0ab58208381a2f1f);
        assertEq(MARIAN_LOCKER.codehash, 0x8022857a6b7062fa9bffc341389177d145795825441b28938b3b3fa5441410b0);
    }

    receive() external payable {}

    function testTask12_UsesRobinhoodEvmBlockNumber() public view {
        if (!enabled) return;
        assertEq(block.number, EVM_BLOCK_NUMBER, "wrong Robinhood EVM block.number");
    }

    function testTask12_CASHCAT() public {
        _run(
            Candidate({
                token: 0x020bfC650A365f8BB26819deAAbF3E21291018b4,
                pool: 0xA70fc67C9F69da90B63a0e4C05D229954574E313,
                tokenCodehash: 0x725781ccca82a0bf9b1f8920b2fe58ea1e4facf46d0db9f50226d6409de890fe,
                poolCodehash: 0xf54b18fdd4021731542b67112c0f0e745ca7ed610df17dae69a13b06dddf92f8,
                positionId: 100,
                locker: NOXA_LOCKER,
                expectedOutputWei: 9_801_000_221_809_066
            })
        );
    }

    function testTask12_DIH() public {
        _run(
            Candidate({
                token: 0x17bb0C898254406b1Ea2e8E99B0C263e26c9E4a4,
                pool: 0x21c37681013d088789C6AeD0C0a665cc7b7C1BfB,
                tokenCodehash: 0xb545320cf7879a16b93d9c367a381d13e23be9d13d13972a109a3c03a880122e,
                poolCodehash: 0xee5880e0485c109dc1c072e9af9b8e2a2404a3bdf3c8662e47cb40c06cb64e9c,
                positionId: 926,
                locker: NOXA_LOCKER,
                expectedOutputWei: 9_801_010_495_186_960
            })
        );
    }

    function testTask12_JUGGERNAUT() public {
        _run(
            Candidate({
                token: 0xD7321801CAae694090694Ff55A9323139F043B88,
                pool: 0x588b0785f50063260003B7790C42f1eF74902746,
                tokenCodehash: 0xba58e03f943d3f67997c9e4623880836b57a04fac6cdef039c8750b451be7ac0,
                poolCodehash: 0x77c81972b2f40568bc06f92e3ad673a833f1c3eb27369740b54d55361f1c3ca4,
                positionId: 274,
                locker: NOXA_LOCKER,
                expectedOutputWei: 9_801_003_181_786_182
            })
        );
    }

    function testTask12_TENDIES() public {
        _run(
            Candidate({
                token: 0x45242320DBB855EeA8Fd36804C6487E10E97FCF9,
                pool: 0x237609918F330ADD285b8bC5f8f2922283D1C4C5,
                tokenCodehash: 0xf680430391b4ba785aa712118ba59d26166adc3fe06cce93e374bcf059438994,
                poolCodehash: 0x9b98726382f028f694ba15f1cc769f840133290d438b34551f3f568219ab2948,
                positionId: 143,
                locker: NOXA_LOCKER,
                expectedOutputWei: 9_801_010_215_453_640
            })
        );
    }

    function testTask12_GME() public {
        _run(
            Candidate({
                token: 0x7e86381A763F0Ecca2bDF27C54eAC403ddD48123,
                pool: 0x90c8C09dD4A6Bf3b0A2DCF179c72a2C8C6e09FeE,
                tokenCodehash: 0x1c31c6c643f56f1eca4a33dc7132d710454293602e5bf47c0f845427cbf2a0a6,
                poolCodehash: 0x3e6cf31c4ae7099b898b9b787465ecbdcc2b1310dcc3454caad88cdf038ab35b,
                positionId: 18,
                locker: NOXA_LOCKER,
                expectedOutputWei: 9_801_014_414_854_978
            })
        );
    }

    function testTask12_KITSU() public {
        _run(
            Candidate({
                token: 0x8d4dFaaA4198b6486E0293Fec914C2B6a821D4DC,
                pool: 0xfF4BA5ff0a3Fc2EFf177F1C6eE09825bf2111434,
                tokenCodehash: 0x62998188cff388f39752314c904115377e2cfd7b583c00a6a107344209ce74a6,
                poolCodehash: 0x8c80c35f2c7f065f0a6536a835a4e9ba7e9eb6bab099d1aeda4ab51c4750950a,
                positionId: 13,
                locker: NOXA_LOCKER,
                expectedOutputWei: 9_801_022_243_491_873
            })
        );
    }

    function testTask12_MARIAN() public {
        _run(
            Candidate({
                token: 0x01637b14B7378B99dE75A64d50656d98488D9a4d,
                pool: 0xFE331fD29b54bCE09D52988FA691e3B18B0A4081,
                tokenCodehash: 0x718a4f479ba8f9c463f50a489dfa986462ae04f11f0e0bcae5f352d1fe9f173c,
                poolCodehash: 0xe6cdd16efcee7bb14009edab3e568965653c17dc182269c757c4396d096a5bd4,
                positionId: 5,
                locker: MARIAN_LOCKER,
                expectedOutputWei: 9_801_017_012_743_905
            })
        );
    }

    function _run(Candidate memory candidate) internal {
        if (!enabled) vm.skip(true);
        assertEq(candidate.token.codehash, candidate.tokenCodehash, "token codehash drift");
        assertEq(candidate.pool.codehash, candidate.poolCodehash, "pool codehash drift");
        assertEq(ITask12V3Factory(V3_FACTORY).getPool(candidate.token, WETH, V3_FEE), candidate.pool, "pool drift");
        assertEq(ITask12V3Pool(candidate.pool).factory(), V3_FACTORY, "factory drift");
        assertEq(ITask12V3Pool(candidate.pool).fee(), V3_FEE, "fee drift");
        _assertPair(candidate.pool, candidate.token);
        _assertPosition(candidate);

        uint256 beforeBuy = IERC20(candidate.token).balanceOf(address(this));
        uint256 bought = ITask12V3Router(V3_ROUTER).exactInputSingle{value: PROBE_ETH}(
            ITask12V3Router.ExactInputSingleParams({
                tokenIn: WETH,
                tokenOut: candidate.token,
                fee: V3_FEE,
                recipient: address(this),
                amountIn: PROBE_ETH,
                amountOutMinimum: 1,
                sqrtPriceLimitX96: 0
            })
        );
        assertGt(bought, 0, "buy returned zero");
        assertEq(IERC20(candidate.token).balanceOf(address(this)) - beforeBuy, bought, "buy transfer tax");

        uint256 receiverBefore = IERC20(candidate.token).balanceOf(RECEIVER);
        assertTrue(IERC20(candidate.token).transfer(RECEIVER, bought), "transfer returned false");
        assertEq(IERC20(candidate.token).balanceOf(RECEIVER) - receiverBefore, bought, "second-wallet transfer tax/cap");
        vm.prank(RECEIVER);
        assertTrue(IERC20(candidate.token).approve(V3_ROUTER, bought), "approve returned false");

        uint256 wethBefore = IERC20(WETH).balanceOf(RECEIVER);
        vm.prank(RECEIVER);
        uint256 sold = ITask12V3Router(V3_ROUTER)
            .exactInputSingle(
                ITask12V3Router.ExactInputSingleParams({
                tokenIn: candidate.token,
                tokenOut: WETH,
                fee: V3_FEE,
                recipient: RECEIVER,
                amountIn: bought,
                amountOutMinimum: 1,
                sqrtPriceLimitX96: 0
            })
            );
        uint256 output = IERC20(WETH).balanceOf(RECEIVER) - wethBefore;
        assertEq(output, sold, "sell output mismatch");
        assertApproxEqAbs(output, candidate.expectedOutputWei, 10, "pinned roundtrip output drift");
        assertGt(output, 0, "roundtrip output zero");
        assertLe((PROBE_ETH - output) * 10_000 / PROBE_ETH, MAX_LOSS_BPS, "roundtrip loss exceeds policy");
        uint256 ethBefore = RECEIVER.balance;
        vm.prank(RECEIVER);
        ITask12WETH(WETH).withdraw(output);
        assertEq(RECEIVER.balance, ethBefore + output, "native ETH output missing");
        emit log_named_uint("native input wei", PROBE_ETH);
        emit log_named_uint("native output wei", output);
    }

    function _assertPair(address pool, address token) internal view {
        address token0 = ITask12V3Pool(pool).token0();
        address token1 = ITask12V3Pool(pool).token1();
        assertTrue((token0 == token && token1 == WETH) || (token0 == WETH && token1 == token), "pair drift");
    }

    function _assertPosition(Candidate memory candidate) internal view {
        assertEq(
            ITask12PositionManager(POSITION_MANAGER).ownerOf(candidate.positionId),
            candidate.locker,
            "LP NFT owner drift"
        );
        (,, address token0, address token1, uint24 fee,,, uint128 liquidity,,,,) =
            ITask12PositionManager(POSITION_MANAGER).positions(candidate.positionId);
        assertTrue(
            (token0 == candidate.token && token1 == WETH) || (token0 == WETH && token1 == candidate.token),
            "NFT pair drift"
        );
        assertEq(fee, V3_FEE, "NFT fee drift");
        assertGt(liquidity, 0, "NFT liquidity zero");
    }
}
