// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {FeeHookTestBase} from "../unit/FeeHookCanonical.t.sol";
import {CapacitySimulation} from "../../script/CapacitySimulation.s.sol";

contract CapacityRouteToken {
    mapping(address => uint256) public balanceOf;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
    }
}

contract CapacityV2Route {
    address public immutable token0;
    address public immutable token1;
    CapacityRouteToken public immutable outputToken;
    uint112 private reserve0;
    uint112 private reserve1;
    uint256 public swapCount;

    constructor(address weth, CapacityRouteToken token, uint112 wethReserve, uint112 tokenReserve) {
        token0 = weth;
        token1 = address(token);
        outputToken = token;
        reserve0 = wethReserve;
        reserve1 = tokenReserve;
    }

    function getReserves() external view returns (uint112, uint112, uint32) {
        return (reserve0, reserve1, uint32(block.timestamp));
    }

    function swapExactETHForTokens(uint256, address[] calldata path, address to, uint256)
        external
        payable
        returns (uint256[] memory amounts)
    {
        require(path.length == 2 && path[0] == token0 && path[1] == token1);
        uint256 inputWithFee = msg.value * 997;
        uint256 output = inputWithFee * reserve1 / (uint256(reserve0) * 1_000 + inputWithFee);
        reserve0 += uint112(msg.value);
        reserve1 -= uint112(output);
        outputToken.mint(to, output);
        ++swapCount;
        amounts = new uint256[](2);
        amounts[0] = msg.value;
        amounts[1] = output;
    }
}

contract CapacitySimulationHarness is CapacitySimulation {
    function requireExact64BitSearchDomain(uint256 upperBound) external pure {
        _requireExact64BitSearchDomain(upperBound);
    }

    function simulateV2Candidate(
        address token,
        address route,
        address weth,
        uint256 netRaise,
        uint256 founderLeg,
        uint256 twalLimit
    ) external returns (CandidateResult memory) {
        Route memory value = Route({
            token: token,
            router: route,
            pool: route,
            weth: weth,
            tokenCodehash: token.codehash,
            poolCodehash: route.codehash,
            fee: 0,
            isV2: true
        });
        return _simulateLegCandidate(value, netRaise, founderLeg, twalLimit);
    }

    function measureQuote(address poolManager, address hook, address metf, bool buy, uint256 nativeNotional)
        external
        returns (QuoteResult memory)
    {
        System memory system;
        system.poolManager = poolManager;
        system.hook = hook;
        system.metf = metf;
        return _measureCanonicalQuote(system, buy, nativeNotional);
    }

    function searchQuoteBoundary(address poolManager, address hook, address metf, bool buy, uint256 lpNative)
        external
        returns (QuoteBoundary memory)
    {
        System memory system;
        system.poolManager = poolManager;
        system.hook = hook;
        system.metf = metf;
        return _binarySearchQuote(system, lpNative, buy);
    }

    receive() external payable {}
}

contract CapacitySimulationIntegrationTest is FeeHookTestBase {
    CapacitySimulationHarness private capacity;

    function setUp() public override {
        super.setUp();
        capacity = new CapacitySimulationHarness();
        vm.deal(address(capacity), 1_000 ether);
        IERC20(Currency.unwrap(currency1)).transfer(address(capacity), 100 ether);
    }

    function test_statefulCandidateExecutesTenGenesisTranchesThenFounderLeg() public {
        CapacityRouteToken token = new CapacityRouteToken();
        address weth = address(0xBEEF);
        CapacityV2Route route = new CapacityV2Route(weth, token, 1_000 ether, 1_000_000 ether);

        CapacitySimulation.CandidateResult memory result =
            capacity.simulateV2Candidate(address(token), address(route), weth, 10 ether, 0.2 ether, 10 ether);

        assertTrue(result.passed);
        assertEq(route.swapCount(), 11, "ten Genesis tranches plus exactly one Founder leg");
        assertLe(result.maxTrancheImpactBps, 200);
        assertLe(result.founderLegImpactBps, 200);
        assertLe(result.cumulativeImpactBps, 200);
    }

    function test_exact64IterationDomainRejectsAnyUpperBoundAboveUint64() public {
        capacity.requireExact64BitSearchDomain(type(uint64).max);
        vm.expectRevert(CapacitySimulation.SearchDomainTooLarge.selector);
        capacity.requireExact64BitSearchDomain(uint256(type(uint64).max) + 1);
    }

    function test_realV4BuyMeasuresProjectAndLpFeesFromDirectionalInputs() public {
        CapacitySimulation.QuoteResult memory quote =
            capacity.measureQuote(address(manager), address(hook), Currency.unwrap(currency1), true, 0.01 ether);
        assertTrue(quote.isBuy);
        assertEq(quote.projectFee, quote.nativeNotional / 100);
        assertEq(quote.poolSpecifiedInput, quote.nativeNotional - quote.projectFee);
        assertEq(quote.lpFee, quote.poolSpecifiedInput - quote.poolSpecifiedInput * 997_000 / 1_000_000);
        assertEq(quote.grossOutput, quote.netOutput);
        assertEq(quote.actualExcludingProjectFee, quote.grossOutput);
    }

    function test_realV4SellMeasuresProjectFeeFromGrossEthAndLpFeeInMetf() public {
        CapacitySimulation.QuoteResult memory quote =
            capacity.measureQuote(address(manager), address(hook), Currency.unwrap(currency1), false, 0.01 ether);
        assertFalse(quote.isBuy);
        assertEq(quote.projectFee, quote.grossOutput / 100, "SELL fee base is gross ETH output");
        assertEq(quote.netOutput + quote.projectFee, quote.grossOutput);
        assertEq(quote.poolSpecifiedInput, quote.inputAmount);
        assertEq(quote.lpFee, quote.inputAmount - quote.inputAmount * 997_000 / 1_000_000);
        assertEq(quote.actualExcludingProjectFee, quote.grossOutput);
    }

    function test_buyAndSellSearchProveAdjacentFailOrExactHardCeiling() public {
        for (uint256 direction; direction < 2; ++direction) {
            CapacitySimulation.QuoteBoundary memory boundary = capacity.searchQuoteBoundary(
                address(manager), address(hook), Currency.unwrap(currency1), direction == 0, 10 ether
            );
            assertTrue(boundary.lastPassCandidatePassed);
            assertLe(boundary.lastPassImpactBps, 200);
            assertFalse(boundary.nextCandidatePassed);
            if (keccak256(bytes(boundary.boundaryReason)) == keccak256("NEXT_CANDIDATE_FAILS_IMPACT")) {
                assertEq(boundary.nextCandidateNative, boundary.lastPassNative + 1);
                assertGt(boundary.nextCandidateImpactBps, 200);
            } else {
                assertEq(keccak256(bytes(boundary.boundaryReason)), keccak256("LP_NATIVE_HALF_CEILING"));
                assertEq(boundary.lastPassNative, 5 ether);
                assertEq(boundary.nextCandidateNative, 0);
                assertEq(boundary.nextCandidateImpactBps, 0);
            }
        }
    }
}
