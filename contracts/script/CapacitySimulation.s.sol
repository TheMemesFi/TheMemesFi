// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Script} from "forge-std/Script.sol";
import {console2} from "forge-std/console2.sol";

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {SwapParams, ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {PoolSwapTest} from "@uniswap/v4-core/src/test/PoolSwapTest.sol";
import {PoolModifyLiquidityTest} from "@uniswap/v4-core/src/test/PoolModifyLiquidityTest.sol";

import {CapacityReceipt} from "../src/libraries/CapacityReceipt.sol";

interface ICapacityV2Router {
    function swapExactETHForTokens(uint256 amountOutMin, address[] calldata path, address to, uint256 deadline)
        external
        payable
        returns (uint256[] memory amounts);
}

interface ICapacityV2Pair {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function getReserves() external view returns (uint112 reserve0, uint112 reserve1, uint32 timestampLast);
}

interface ICapacityV3Router {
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

interface ICapacityV3Pool {
    function token0() external view returns (address);
    function token1() external view returns (address);
    function slot0()
        external
        view
        returns (
            uint160 sqrtPriceX96,
            int24 tick,
            uint16 observationIndex,
            uint16 observationCardinality,
            uint16 observationCardinalityNext,
            uint8 feeProtocol,
            bool unlocked
        );
}

interface ICapacityGenesis {
    function minExecutableTranche() external view returns (uint256);
    function minRaise() external view returns (uint256);
    function maxRaise() external view returns (uint256);
    function perWalletCap() external view returns (uint256);
    function routeHash() external view returns (bytes32);
    function expectedSeedConfigHash() external view returns (bytes32);
    function requiredFounderNotional() external view returns (uint256);
}

interface ICapacitySeed {
    function basketEth() external view returns (uint256);
    function lpNativeBudget() external view returns (uint256);
    function requiredFounderNotional() external view returns (uint256);
    function seedConfigHash() external view returns (bytes32);
    function lock() external view returns (address);
}

interface ICapacityHook {
    function projectFeeBps() external view returns (uint16);
    function LP_FEE() external view returns (uint24);
    function TICK_SPACING() external view returns (int24);
    function canonicalPoolId() external view returns (bytes32);
    function initializer() external view returns (address);
    function feeCollector() external view returns (address);
}

interface ICapacityMETF is IERC20 {
    function vault() external view returns (address);
    function mint(address to, uint256 amount) external;
}

interface ICapacityValidation {
    struct ExecutionInputs {
        uint256 seedLegEth;
        uint256 lpNativeBudget;
        uint256 seedShares;
        uint256 metfSupply;
        uint256[5] acquired;
        uint256[5] deposited;
        uint256[5] liveVaultBalances;
        uint256[5] bootstrapReceived;
        uint256[5] deferredUnits;
    }

    struct ExecutionResult {
        uint256 conservativeNavX128;
        uint160 sqrtPriceX96;
        int24 initialTick;
        uint128 liquidity;
        uint256 lpNative;
        uint256 lpMetf;
    }

    function deriveExecution(ExecutionInputs calldata inputs) external pure returns (ExecutionResult memory result);
}

/// @notice Same-run Robinhood-mainnet capacity simulation entrypoint.
/// @dev This script never broadcasts and never reads a private key.  The
/// production Python boundary invokes `simulate` only after Task-10/11/12
/// semantic validation and a clean content-addressed Git check.  Until Task 12
/// supplies numeric native-ETH TWAL evidence, `simulate` fails closed rather
/// than relabelling current spot liquidity as a 24-hour average.
contract CapacitySimulation is Script {
    using PoolIdLibrary for PoolKey;
    using StateLibrary for IPoolManager;

    uint256 internal constant CHAIN_ID = 4_663;
    uint256 internal constant Q96 = 1 << 96;
    uint256 internal constant Q128 = 1 << 128;
    uint256 internal constant GENESIS_SUPPLY = 1_000_000_000e18;
    uint256 internal constant DEAD_START_SHARES = 1_000_000;
    uint256 internal constant PIPS = 1_000_000;
    uint256 internal constant BPS = 10_000;
    uint256 internal constant PROJECT_FEE_BPS = 100;
    uint24 internal constant LP_FEE_PIPS = 3_000;
    uint256 internal constant MAX_IMPACT_BPS = 200;
    uint256 internal constant TWAL_ALLOCATION_BPS = 1_000;
    uint256 internal constant TRANCHE_COUNT = 10;
    uint256 internal constant BINARY_ITERATIONS = 64;
    uint256 internal constant CAP_GRANULARITY = 5_000;
    uint256 internal constant MAX_TRANSACTION_EXECUTION_GAS = 15_000_000;
    int24 internal constant TICK_LOWER = -887_220;
    int24 internal constant TICK_UPPER = 887_220;
    bytes32 internal constant CAPACITY_INPUT_TYPE = keccak256("metf.phase0.capacity-simulation-input");
    bytes32 internal constant ROUTE_CANDIDATE_TYPE = keccak256("metf.phase0.predeployment-route-candidate");

    error InvalidInput();
    error ArtifactHashMismatch();
    error WrongChain();
    error SnapshotReorged();
    error CodehashChanged();
    error AdmissionNotLaunchable();
    error MissingAuthenticatedTwalEvidence();
    error PolicyMismatch();
    error LivePolicyMismatch();
    error CapacityBelowMinimum();
    error PoolAlreadyInitialized();
    error SwapFailed();
    error SupplyMismatch();
    error SearchDomainTooLarge();

    struct Route {
        address token;
        address router;
        address pool;
        address weth;
        bytes32 tokenCodehash;
        bytes32 poolCodehash;
        uint24 fee;
        bool isV2;
    }

    struct TwalMetric {
        uint256 nativeWei;
        string[] evidenceSha256;
    }

    struct System {
        address deploymentFactory;
        address genesis;
        address seed;
        address hook;
        address metf;
        address lock;
        address poolManager;
        address validationLibrary;
        bytes32 routeHash;
        bytes32 seedConfigHash;
        bytes32 canonicalPoolId;
        uint256 minExecutableTranche;
        uint256 minRaise;
        uint256 maxRaise;
        uint256 perWalletCap;
        uint256 basketEth;
        uint256 lpNativeBudget;
        uint256 founderNotional;
    }

    struct LegResult {
        uint256 capacityNetRaise;
        bool capacityCandidatePassed;
        uint256 nextCandidateNetRaise;
        bool nextCandidatePassed;
        string boundaryReason;
        uint256 twal24hNative;
        uint256 genesisLegInput;
        uint256 founderLegInput;
        uint256 maxTrancheImpactBps;
        uint256 founderLegImpactBps;
        uint256 cumulativeImpactBps;
    }

    struct CandidateResult {
        bool passed;
        uint256 maxTrancheImpactBps;
        uint256 founderLegImpactBps;
        uint256 cumulativeImpactBps;
    }

    struct QuoteResult {
        bool isBuy;
        uint256 nativeNotional;
        uint256 inputAmount;
        uint256 poolSpecifiedInput;
        uint256 curveInput;
        uint256 grossOutput;
        uint256 netOutput;
        uint256 projectFee;
        uint256 lpFee;
        uint256 referenceOutput;
        uint256 actualExcludingProjectFee;
        uint256 impactBps;
    }

    struct QuoteBoundary {
        uint256 lastPassNative;
        uint256 lastPassImpactBps;
        bool lastPassCandidatePassed;
        uint256 nextCandidateNative;
        uint256 nextCandidateImpactBps;
        bool nextCandidatePassed;
        string boundaryReason;
    }

    struct SeedSimulation {
        uint256 seedShares;
        uint256 finalSupply;
        uint256 lockBalance;
        ICapacityValidation.ExecutionResult execution;
    }

    struct RunResult {
        uint256 observedHeadBlock;
        uint256 observedHeadTimestamp;
        LegResult[5] legs;
        QuoteResult[6] quotes;
        QuoteBoundary maxBuy;
        QuoteBoundary maxSell;
        SeedSimulation seed;
    }

    /// @notice Exact Solidity side of the Python/Solidity EIP-712 cross-check.
    function crossCheckDigest(string calldata inputPath) external view {
        string memory raw = vm.readFile(inputPath);
        CapacityReceipt.CapacityReceiptData memory data = CapacityReceipt.CapacityReceiptData({
            chainId: _parseDecimal(vm.parseJsonString(raw, ".receiptData.chainId")),
            genesis: vm.parseJsonAddress(raw, ".receiptData.genesis"),
            routesHash: vm.parseJsonBytes32(raw, ".receiptData.routesHash"),
            seedConfigHash: vm.parseJsonBytes32(raw, ".receiptData.seedConfigHash"),
            snapshotBlock: _parseDecimal(vm.parseJsonString(raw, ".receiptData.snapshotBlock")),
            snapshotTimestamp: _parseDecimal(vm.parseJsonString(raw, ".receiptData.snapshotTimestamp")),
            cap: _parseDecimal(vm.parseJsonString(raw, ".receiptData.cap")),
            founderNotional: _parseDecimal(vm.parseJsonString(raw, ".receiptData.founderNotional")),
            expiresAt: _parseDecimal(vm.parseJsonString(raw, ".receiptData.expiresAt")),
            nonce: _parseDecimal(vm.parseJsonString(raw, ".receiptData.nonce"))
        });
        console2.log("CAPACITY_SOLIDITY_DIGEST:", vm.toString(CapacityReceipt.digest(data)));
    }

    /// @notice Live route/snapshot smoke for the predeployment candidate.
    /// @dev This intentionally reports UNKNOWN: a route smoke is not a capacity
    /// receipt and cannot author a PASS result or EIP-712 digest.
    function dryRun(string calldata routeCandidatePath) external {
        string memory route = vm.readFile(routeCandidatePath);
        if (
            vm.parseJsonUint(route, ".schemaVersion") != 1
                || keccak256(bytes(vm.parseJsonString(route, ".manifestType"))) != ROUTE_CANDIDATE_TYPE
                || vm.parseJsonUint(route, ".chainId") != CHAIN_ID
        ) revert InvalidInput();

        uint256 snapshotBlock = vm.parseJsonUint(route, ".snapshot.blockNumber");
        bytes32 snapshotHash = vm.parseJsonBytes32(route, ".snapshot.blockHash");
        string memory rpcUrl = vm.parseJsonString(route, ".rpcUrl");
        vm.createSelectFork(rpcUrl, snapshotBlock);
        if (block.chainid != CHAIN_ID || block.number != snapshotBlock) revert WrongChain();
        vm.roll(snapshotBlock + 1);
        if (blockhash(snapshotBlock) != snapshotHash) revert SnapshotReorged();

        for (uint256 i; i < 5; ++i) {
            string memory prefix = string.concat(".tokens[", vm.toString(i), "]");
            if (vm.parseJsonUint(route, string.concat(prefix, ".index")) != i) revert InvalidInput();
            _requireCodehash(
                vm.parseJsonAddress(route, string.concat(prefix, ".address")),
                vm.parseJsonBytes32(route, string.concat(prefix, ".tokenCodehash"))
            );
            _requireCodehash(
                vm.parseJsonAddress(route, string.concat(prefix, ".route.pool")),
                vm.parseJsonBytes32(route, string.concat(prefix, ".route.poolCodehash"))
            );
        }

        console2.log(
            "CAPACITY_DRY_RUN_JSON:",
            '{"receiptType":"metf.phase0.capacity-dry-run","status":"UNKNOWN","blocker":"authenticated Task12 native TWAL and finalized Task10 graph required"}'
        );
    }

    /// @notice Production entrypoint used only from scanner.metf.capacity.
    /// @dev Ten Genesis tranches and the Founder basket leg execute sequentially
    /// on one persistent fork for every binary-search probe.  The canonical v4
    /// pool is then seeded in the same fork state for isolated two-direction
    /// quote measurements. Nothing is broadcast.
    function simulate(string calldata inputPath) external {
        string memory input = vm.readFile(inputPath);
        if (
            vm.parseJsonUint(input, ".schemaVersion") != 1
                || keccak256(bytes(vm.parseJsonString(input, ".manifestType"))) != CAPACITY_INPUT_TYPE
                || vm.parseJsonUint(input, ".chainId") != CHAIN_ID
        ) revert InvalidInput();

        string memory policy = _readBoundArtifact(input, ".capacityPolicyPath", ".capacityPolicySha256");
        string memory route = _readBoundArtifact(input, ".routeCandidatePath", ".routeCandidateSha256");
        string memory deployment = _readBoundArtifact(input, ".deploymentReceiptPath", ".deploymentReceiptSha256");
        string memory admission = _readBoundArtifact(input, ".admissionReceiptPath", ".admissionReceiptSha256");
        if (!vm.parseJsonBool(admission, ".launchable")) revert AdmissionNotLaunchable();
        if (
            vm.parseJsonUint(route, ".schemaVersion") != 1
                || keccak256(bytes(vm.parseJsonString(route, ".manifestType"))) != ROUTE_CANDIDATE_TYPE
                || vm.parseJsonUint(route, ".chainId") != CHAIN_ID
        ) revert InvalidInput();

        _validatePolicy(policy);
        uint256 snapshotBlock = vm.parseJsonUint(input, ".snapshotBlock");
        bytes32 snapshotHash = vm.parseJsonBytes32(input, ".snapshotBlockHash");
        uint256 snapshotTimestamp = vm.parseJsonUint(input, ".snapshotTimestamp");
        string memory rpcUrl = vm.parseJsonString(admission, ".rpcUrl");

        uint256 headFork = vm.createFork(rpcUrl);
        vm.selectFork(headFork);
        if (block.chainid != CHAIN_ID) revert WrongChain();
        uint256 observedHeadBlock = block.number;
        uint256 observedHeadTimestamp = block.timestamp;
        if (
            observedHeadBlock < snapshotBlock || observedHeadTimestamp < snapshotTimestamp
                || observedHeadTimestamp > snapshotTimestamp + 1 hours
        ) revert SnapshotReorged();

        vm.createSelectFork(rpcUrl, snapshotBlock);
        // The Task-12 timestamp is block-pinned evidence; exact equality is the
        // reorg check, not a validator-controlled application deadline.
        // forge-lint: disable-next-line(block-timestamp)
        if (block.chainid != CHAIN_ID || block.number != snapshotBlock || block.timestamp != snapshotTimestamp) {
            revert WrongChain();
        }
        vm.roll(snapshotBlock + 1);
        if (blockhash(snapshotBlock) != snapshotHash) revert SnapshotReorged();
        vm.createSelectFork(rpcUrl, snapshotBlock);

        (Route[5] memory routes, TwalMetric[5] memory twals) = _loadRoutesAndTwal(deployment, admission);
        System memory system = _loadAndValidateSystem(deployment);
        if (
            vm.parseJsonBytes32(admission, ".routeHash") != system.routeHash
                || vm.parseJsonUint(admission, ".snapshotBlock") != snapshotBlock
                || vm.parseJsonBytes32(admission, ".snapshotBlockHash") != snapshotHash
                || vm.parseJsonUint(admission, ".snapshotTimestamp") != snapshotTimestamp
        ) revert InvalidInput();

        vm.deal(address(this), type(uint128).max);
        uint256 baseState = vm.snapshotState();
        RunResult memory result;
        result.observedHeadBlock = observedHeadBlock;
        result.observedHeadTimestamp = observedHeadTimestamp;
        for (uint256 i; i < 5; ++i) {
            result.legs[i] = _binarySearchLeg(routes[i], twals[i].nativeWei, system);
        }

        uint256 weakest = result.legs[0].capacityNetRaise;
        for (uint256 i = 1; i < 5; ++i) {
            if (result.legs[i].capacityNetRaise < weakest) weakest = result.legs[i].capacityNetRaise;
        }
        uint256 cap = _alignDown(Math.mulDiv(weakest, 100, 99), CAP_GRANULARITY);
        if (cap < system.minRaise || cap > system.maxRaise) revert CapacityBelowMinimum();
        uint256 netRaise = cap - cap / 100;
        if (netRaise % 50 != 0) revert InvalidInput();

        if (!vm.revertToState(baseState)) revert InvalidInput();
        (uint256[5] memory bootstrap, uint256[5] memory acquired) =
            _executeFinalBasket(routes, netRaise, system.basketEth);
        result.seed = _deriveAndSeedCanonicalPool(system, bootstrap, acquired);

        uint256 quoteIndex;
        uint256[3] memory sizes = [uint256(0.01 ether), uint256(0.025 ether), uint256(0.05 ether)];
        for (uint256 direction; direction < 2; ++direction) {
            for (uint256 j; j < 3; ++j) {
                uint256 quoteProbe = vm.snapshotState();
                result.quotes[quoteIndex++] = _measureCanonicalQuote(system, direction == 0, sizes[j]);
                if (!vm.revertToState(quoteProbe)) revert InvalidInput();
            }
        }
        result.maxBuy = _binarySearchQuote(system, result.seed.execution.lpNative, true);
        result.maxSell = _binarySearchQuote(system, result.seed.execution.lpNative, false);
        if (Math.min(result.maxBuy.lastPassNative, result.maxSell.lastPassNative) < 0.05 ether) {
            revert CapacityBelowMinimum();
        }

        string memory output =
            _simulationJson(input, system, twals, result, snapshotBlock, snapshotHash, snapshotTimestamp);
        console2.log("CAPACITY_SIMULATION_JSON:", output);
    }

    function _validatePolicy(string memory policy) internal pure {
        if (
            vm.parseJsonUint(policy, ".schemaVersion") != 1
                || keccak256(bytes(vm.parseJsonString(policy, ".policyType")))
                    != keccak256("metf.phase0.capacity-policy") || vm.parseJsonUint(policy, ".chainId") != CHAIN_ID
                || vm.parseJsonUint(policy, ".basketSize") != 5
                || vm.parseJsonUint(policy, ".projectFeeBps") != PROJECT_FEE_BPS
                || vm.parseJsonUint(policy, ".canonicalPoolLpFeePips") != LP_FEE_PIPS
                || vm.parseJsonUint(policy, ".maximumModeledPriceImpactBps") != MAX_IMPACT_BPS
                || vm.parseJsonUint(policy, ".maximumTwalAllocationBps") != TWAL_ALLOCATION_BPS
                || _parseDecimal(vm.parseJsonString(policy, ".minimumRecommendedOrderWei")) != 0.05 ether
                || vm.parseJsonUint(policy, ".safetyMarginBps") != 2_500
                || vm.parseJsonUint(policy, ".receiptFreshnessSeconds") != 1 hours
                || vm.parseJsonUint(policy, ".genesisTrancheCount") != TRANCHE_COUNT
                || _parseDecimal(vm.parseJsonString(policy, ".genesisCommitmentGranularityWei")) != 500
                || _parseDecimal(vm.parseJsonString(policy, ".tenTrancheCapGranularityWei")) != CAP_GRANULARITY
                || vm.parseJsonUint(policy, ".binarySearchIterations") != BINARY_ITERATIONS
                || vm.parseJsonUint(policy, ".gasReserveMultiplierBps") != 20_000
                || _parseDecimal(vm.parseJsonString(policy, ".maximumTransactionExecutionGasUnits"))
                    != MAX_TRANSACTION_EXECUTION_GAS
        ) revert PolicyMismatch();
        string[] memory sizes = vm.parseJsonStringArray(policy, ".quoteSizesWei");
        if (
            sizes.length != 3 || _parseDecimal(sizes[0]) != 0.01 ether || _parseDecimal(sizes[1]) != 0.025 ether
                || _parseDecimal(sizes[2]) != 0.05 ether
        ) revert PolicyMismatch();
    }

    function _loadRoutesAndTwal(string memory deployment, string memory admission)
        internal
        view
        returns (Route[5] memory routes, TwalMetric[5] memory twals)
    {
        address weth = vm.parseJsonAddress(deployment, ".routeInfrastructure.weth.address");
        _requireBinding(deployment, ".routeInfrastructure.weth");
        for (uint256 i; i < 5; ++i) {
            string memory routePrefix = string.concat(".routes[", vm.toString(i), "]");
            string memory tokenPrefix = string.concat(".tokens[", vm.toString(i), "]");
            if (
                vm.parseJsonUint(deployment, string.concat(routePrefix, ".index")) != i
                    || vm.parseJsonUint(deployment, string.concat(tokenPrefix, ".index")) != i
            ) revert InvalidInput();
            string memory venue = vm.parseJsonString(deployment, string.concat(routePrefix, ".venue"));
            bool isV2 = keccak256(bytes(venue)) == keccak256("v2");
            if (!isV2 && keccak256(bytes(venue)) != keccak256("v3")) revert InvalidInput();
            Route memory route;
            route.token = vm.parseJsonAddress(deployment, string.concat(routePrefix, ".token"));
            route.router = vm.parseJsonAddress(deployment, string.concat(routePrefix, ".router"));
            route.pool = vm.parseJsonAddress(deployment, string.concat(routePrefix, ".pool"));
            route.weth = weth;
            route.tokenCodehash = vm.parseJsonBytes32(deployment, string.concat(tokenPrefix, ".tokenCodehash"));
            route.poolCodehash = vm.parseJsonBytes32(deployment, string.concat(routePrefix, ".poolCodehash"));
            route.fee = uint24(vm.parseJsonUint(deployment, string.concat(routePrefix, ".fee")));
            route.isV2 = isV2;
            if (
                route.token != vm.parseJsonAddress(deployment, string.concat(tokenPrefix, ".address"))
                    || (isV2 && route.fee != 0) || (!isV2 && route.fee == 0)
            ) revert InvalidInput();
            _requireCodehash(route.token, route.tokenCodehash);
            _requireCodehash(route.pool, route.poolCodehash);
            routes[i] = route;

            string memory receiptToken = string.concat(".tokens[", vm.toString(i), "]");
            if (
                vm.parseJsonUint(admission, string.concat(receiptToken, ".index")) != i
                    || keccak256(
                            bytes(
                                vm.parseJsonString(admission, string.concat(receiptToken, ".gates.minimum_twal.status"))
                            )
                        ) != keccak256("PASS")
            ) revert MissingAuthenticatedTwalEvidence();
            string memory metricPrefix = string.concat(receiptToken, ".metrics");
            uint256 nativeTwal =
                _parseDecimal(vm.parseJsonString(admission, string.concat(metricPrefix, ".twal24hNativeWei")));
            uint256 usdTwal =
                _parseDecimal(vm.parseJsonString(admission, string.concat(metricPrefix, ".twal24hUsdMicros")));
            uint256 observation = vm.parseJsonUint(admission, string.concat(metricPrefix, ".twalObservationSeconds"));
            uint256 samples = vm.parseJsonUint(admission, string.concat(metricPrefix, ".twalSampleCount"));
            string[] memory metricEvidence =
                vm.parseJsonStringArray(admission, string.concat(metricPrefix, ".twalEvidenceSha256"));
            string[] memory gateEvidence =
                vm.parseJsonStringArray(admission, string.concat(receiptToken, ".gates.minimum_twal.evidenceSha256"));
            if (
                nativeTwal == 0 || usdTwal == 0 || observation < 1 days || samples < 2
                    || !_sameCanonicalEvidence(metricEvidence, gateEvidence)
            ) revert MissingAuthenticatedTwalEvidence();
            twals[i] = TwalMetric({nativeWei: nativeTwal, evidenceSha256: metricEvidence});
        }
    }

    function _loadAndValidateSystem(string memory deployment) internal view returns (System memory system) {
        bytes32 deploymentStatus = keccak256(bytes(vm.parseJsonString(deployment, ".deploymentStatus")));
        if (
            keccak256(bytes(vm.parseJsonString(deployment, ".receiptType"))) != keccak256("metf.phase0.deployment")
                || (deploymentStatus != keccak256("local-rehearsal")
                    && deploymentStatus != keccak256("untrusted-rpc-archive"))
                || vm.parseJsonUint(deployment, ".chainId") != CHAIN_ID
        ) revert InvalidInput();
        system.deploymentFactory = _requireBinding(deployment, ".deploymentFactory");
        system.genesis = _requireBinding(deployment, ".contracts.genesisEscrow");
        system.seed = _requireBinding(deployment, ".contracts.liquiditySeedEscrow");
        system.hook = _requireBinding(deployment, ".contracts.feeHook");
        system.metf = _requireBinding(deployment, ".contracts.metf");
        system.lock = _requireBinding(deployment, ".contracts.liquidityLock");
        system.poolManager = _requireBinding(deployment, ".infrastructure.poolManager");
        system.validationLibrary = _requireBinding(deployment, ".libraries.liquiditySeedValidation");
        system.routeHash = vm.parseJsonBytes32(deployment, ".routeHash");
        system.seedConfigHash = vm.parseJsonBytes32(deployment, ".seedConfigHash");
        system.canonicalPoolId = vm.parseJsonBytes32(deployment, ".canonicalPoolKey.poolId");
        system.minExecutableTranche = vm.parseJsonUint(deployment, ".genesisPolicy.minExecutableTranche");
        system.minRaise = vm.parseJsonUint(deployment, ".genesisPolicy.minRaise");
        system.maxRaise = vm.parseJsonUint(deployment, ".genesisPolicy.maxRaise");
        system.perWalletCap = vm.parseJsonUint(deployment, ".genesisPolicy.perWalletCap");
        system.basketEth = vm.parseJsonUint(deployment, ".seedPolicy.basketEth");
        system.lpNativeBudget = vm.parseJsonUint(deployment, ".seedPolicy.lpNativeBudget");
        system.founderNotional = vm.parseJsonUint(deployment, ".requiredFounderNotional");

        ICapacityGenesis genesis = ICapacityGenesis(system.genesis);
        ICapacitySeed seed = ICapacitySeed(system.seed);
        ICapacityHook hook = ICapacityHook(system.hook);
        if (
            genesis.minExecutableTranche() != system.minExecutableTranche || genesis.minRaise() != system.minRaise
                || genesis.maxRaise() != system.maxRaise || genesis.perWalletCap() != system.perWalletCap
                || genesis.routeHash() != system.routeHash || genesis.expectedSeedConfigHash() != system.seedConfigHash
                || genesis.requiredFounderNotional() != system.founderNotional || seed.basketEth() != system.basketEth
                || seed.lpNativeBudget() != system.lpNativeBudget
                || seed.requiredFounderNotional() != system.founderNotional
                || seed.seedConfigHash() != system.seedConfigHash || seed.lock() != system.lock
                || hook.projectFeeBps() != PROJECT_FEE_BPS || hook.LP_FEE() != LP_FEE_PIPS || hook.TICK_SPACING() != 60
                || hook.canonicalPoolId() != system.canonicalPoolId || hook.initializer() != system.seed
                || system.founderNotional != system.basketEth + system.lpNativeBudget || system.basketEth % 5 != 0
                || system.maxRaise % 500 != 0
        ) revert LivePolicyMismatch();
        uint256 alignedMin = _alignUp(system.minExecutableTranche, 5);
        uint256 requiredRaise = _alignUp(Math.mulDiv(alignedMin, 1_000, 99, Math.Rounding.Ceil), 500);
        uint256 expectedMinRaise = Math.max(1 ether, requiredRaise);
        uint256 expectedWalletCap = _alignDown(Math.min(0.5 ether, system.maxRaise / 10), 500);
        if (
            alignedMin != system.minExecutableTranche || expectedMinRaise != system.minRaise
                || expectedWalletCap != system.perWalletCap || system.maxRaise < system.minRaise
        ) revert LivePolicyMismatch();
        if (
            vm.parseJsonAddress(deployment, ".canonicalPoolKey.currency0") != address(0)
                || vm.parseJsonAddress(deployment, ".canonicalPoolKey.currency1") != system.metf
                || vm.parseJsonUint(deployment, ".canonicalPoolKey.fee") != LP_FEE_PIPS
                || vm.parseJsonInt(deployment, ".canonicalPoolKey.tickSpacing") != 60
                || vm.parseJsonAddress(deployment, ".canonicalPoolKey.hooks") != system.hook
        ) revert LivePolicyMismatch();
    }

    function _requireBinding(string memory json, string memory prefix) internal view returns (address target) {
        target = vm.parseJsonAddress(json, string.concat(prefix, ".address"));
        _requireCodehash(target, vm.parseJsonBytes32(json, string.concat(prefix, ".codehash")));
    }

    function _sameCanonicalEvidence(string[] memory left, string[] memory right) internal pure returns (bool) {
        if (left.length == 0 || left.length != right.length) return false;
        bytes32 previous;
        for (uint256 i; i < left.length; ++i) {
            bytes memory raw = bytes(left[i]);
            if (raw.length != 64 || keccak256(raw) != keccak256(bytes(right[i]))) return false;
            bytes32 parsed = _parseBareSha256(left[i]);
            if (i != 0 && uint256(parsed) <= uint256(previous)) return false;
            previous = parsed;
        }
        return true;
    }

    function _binarySearchLeg(Route memory route, uint256 twalNative, System memory system)
        internal
        returns (LegResult memory result)
    {
        uint256 founderLeg = system.basketEth / 5;
        uint256 twalLimit = Math.mulDiv(twalNative, TWAL_ALLOCATION_BPS, BPS);
        if (founderLeg >= twalLimit) return result;
        uint256 deployedNetCeiling = system.maxRaise - system.maxRaise / 100;
        uint256 twalNetCeiling = (twalLimit - founderLeg) * 5;
        uint256 highUnits = _alignDown(Math.min(deployedNetCeiling, twalNetCeiling), 50) / 50;
        _requireExact64BitSearchDomain(highUnits);
        uint256 ceilingUnits = highUnits;
        uint256 lowUnits;
        for (uint256 iteration; iteration < BINARY_ITERATIONS; ++iteration) {
            if (lowUnits == highUnits) continue;
            uint256 middle = lowUnits + (highUnits - lowUnits + 1) / 2;
            uint256 probe = vm.snapshotState();
            CandidateResult memory candidate = _simulateLegCandidate(route, middle * 50, founderLeg, twalLimit);
            if (!vm.revertToState(probe)) revert InvalidInput();
            if (candidate.passed) lowUnits = middle;
            else highUnits = middle - 1;
        }
        result.capacityNetRaise = lowUnits * 50;
        result.twal24hNative = twalNative;
        result.genesisLegInput = result.capacityNetRaise / 5;
        result.founderLegInput = founderLeg;
        if (result.capacityNetRaise != 0) {
            uint256 finalProbe = vm.snapshotState();
            CandidateResult memory finalResult =
                _simulateLegCandidate(route, result.capacityNetRaise, founderLeg, twalLimit);
            if (!vm.revertToState(finalProbe) || !finalResult.passed) revert InvalidInput();
            result.capacityCandidatePassed = true;
            result.maxTrancheImpactBps = finalResult.maxTrancheImpactBps;
            result.founderLegImpactBps = finalResult.founderLegImpactBps;
            result.cumulativeImpactBps = finalResult.cumulativeImpactBps;
            if (lowUnits < ceilingUnits) {
                result.nextCandidateNetRaise = (lowUnits + 1) * 50;
                uint256 nextProbe = vm.snapshotState();
                CandidateResult memory nextResult =
                    _simulateLegCandidate(route, result.nextCandidateNetRaise, founderLeg, twalLimit);
                if (!vm.revertToState(nextProbe) || nextResult.passed) revert InvalidInput();
                result.nextCandidatePassed = nextResult.passed;
                result.boundaryReason = "NEXT_CANDIDATE_FAILS_IMPACT";
            } else if (twalNetCeiling <= deployedNetCeiling) {
                result.boundaryReason = "TWAL_CEILING";
            } else {
                result.boundaryReason = "DEPLOYED_MAX_CEILING";
            }
        }
    }

    function _requireExact64BitSearchDomain(uint256 upperBound) internal pure {
        if (upperBound > type(uint64).max) revert SearchDomainTooLarge();
    }

    function _simulateLegCandidate(Route memory route, uint256 netRaise, uint256 founderLeg, uint256 twalLimit)
        internal
        returns (CandidateResult memory result)
    {
        if (netRaise == 0 || netRaise % 50 != 0 || netRaise / 5 + founderLeg > twalLimit) return result;
        uint256 trancheLeg = netRaise / 50;
        if (trancheLeg == 0) return result;
        uint256 initialTrancheReference = _routeReferenceOutput(route, trancheLeg);
        uint256 initialFounderReference = _routeReferenceOutput(route, founderLeg);
        uint256 totalActual;
        for (uint256 i; i < TRANCHE_COUNT; ++i) {
            uint256 expectedOutput = _routeReferenceOutput(route, trancheLeg);
            uint256 actual = _buyRoute(route, trancheLeg);
            uint256 impact = _impact(expectedOutput, actual);
            if (impact > result.maxTrancheImpactBps) result.maxTrancheImpactBps = impact;
            totalActual += actual;
        }
        uint256 founderReference = _routeReferenceOutput(route, founderLeg);
        uint256 founderActual = _buyRoute(route, founderLeg);
        result.founderLegImpactBps = _impact(founderReference, founderActual);
        totalActual += founderActual;
        uint256 cumulativeReference = initialTrancheReference * TRANCHE_COUNT + initialFounderReference;
        result.cumulativeImpactBps = _impact(cumulativeReference, totalActual);
        result.passed = result.maxTrancheImpactBps <= MAX_IMPACT_BPS && result.founderLegImpactBps <= MAX_IMPACT_BPS
            && result.cumulativeImpactBps <= MAX_IMPACT_BPS;
    }

    function _routeReferenceOutput(Route memory route, uint256 grossNative)
        internal
        view
        returns (uint256 expectedOutput)
    {
        uint256 effectiveInput;
        if (route.isV2) {
            effectiveInput = Math.mulDiv(grossNative, 997, 1_000);
            (uint112 reserve0, uint112 reserve1,) = ICapacityV2Pair(route.pool).getReserves();
            address token0 = ICapacityV2Pair(route.pool).token0();
            address token1 = ICapacityV2Pair(route.pool).token1();
            if (token0 == route.weth && token1 == route.token) {
                expectedOutput = Math.mulDiv(effectiveInput, uint256(reserve1), uint256(reserve0));
            } else if (token1 == route.weth && token0 == route.token) {
                expectedOutput = Math.mulDiv(effectiveInput, uint256(reserve0), uint256(reserve1));
            } else {
                revert InvalidInput();
            }
        } else {
            effectiveInput = Math.mulDiv(grossNative, PIPS - route.fee, PIPS);
            (uint160 sqrtPriceX96,,,,,,) = ICapacityV3Pool(route.pool).slot0();
            address token0 = ICapacityV3Pool(route.pool).token0();
            address token1 = ICapacityV3Pool(route.pool).token1();
            if (token0 == route.weth && token1 == route.token) {
                expectedOutput = _token1PerToken0(effectiveInput, sqrtPriceX96);
            } else if (token1 == route.weth && token0 == route.token) {
                expectedOutput = _token0PerToken1(effectiveInput, sqrtPriceX96);
            } else {
                revert InvalidInput();
            }
        }
        if (expectedOutput == 0) revert SwapFailed();
    }

    function _buyRoute(Route memory route, uint256 amount) internal returns (uint256 received) {
        uint256 beforeBalance = IERC20(route.token).balanceOf(address(this));
        if (route.isV2) {
            address[] memory path = new address[](2);
            path[0] = route.weth;
            path[1] = route.token;
            ICapacityV2Router(route.router).swapExactETHForTokens{value: amount}(
                1, path, address(this), block.timestamp
            );
        } else {
            ICapacityV3Router(route.router).exactInputSingle{value: amount}(
                ICapacityV3Router.ExactInputSingleParams({
                    tokenIn: route.weth,
                    tokenOut: route.token,
                    fee: route.fee,
                    recipient: address(this),
                    amountIn: amount,
                    amountOutMinimum: 1,
                    sqrtPriceLimitX96: 0
                })
            );
        }
        received = IERC20(route.token).balanceOf(address(this)) - beforeBalance;
        if (received == 0) revert SwapFailed();
    }

    function _token1PerToken0(uint256 amount0, uint160 sqrtPriceX96) internal pure returns (uint256) {
        return Math.mulDiv(Math.mulDiv(amount0, sqrtPriceX96, Q96), sqrtPriceX96, Q96);
    }

    function _token0PerToken1(uint256 amount1, uint160 sqrtPriceX96) internal pure returns (uint256) {
        return Math.mulDiv(Math.mulDiv(amount1, Q96, sqrtPriceX96), Q96, sqrtPriceX96);
    }

    function _impact(uint256 expectedOutput, uint256 actual) internal pure returns (uint256) {
        if (expectedOutput == 0) revert SwapFailed();
        if (actual >= expectedOutput) return 0;
        return Math.ceilDiv((expectedOutput - actual) * BPS, expectedOutput);
    }

    function _executeFinalBasket(Route[5] memory routes, uint256 netRaise, uint256 basketEth)
        internal
        returns (uint256[5] memory bootstrap, uint256[5] memory acquired)
    {
        uint256 trancheLeg = netRaise / 50;
        uint256 founderLeg = basketEth / 5;
        if (trancheLeg == 0 || netRaise % 50 != 0 || founderLeg == 0) revert InvalidInput();
        for (uint256 tranche; tranche < TRANCHE_COUNT; ++tranche) {
            for (uint256 i; i < 5; ++i) {
                bootstrap[i] += _buyRoute(routes[i], trancheLeg);
            }
        }
        for (uint256 i; i < 5; ++i) {
            acquired[i] = _buyRoute(routes[i], founderLeg);
        }
    }

    function _deriveAndSeedCanonicalPool(System memory system, uint256[5] memory bootstrap, uint256[5] memory acquired)
        internal
        returns (SeedSimulation memory result)
    {
        uint256 seedShares = type(uint256).max;
        uint256[5] memory deposited;
        for (uint256 i; i < 5; ++i) {
            if (bootstrap[i] == 0 || acquired[i] == 0) revert SwapFailed();
            uint256 candidate = Math.mulDiv(acquired[i], GENESIS_SUPPLY + 1, bootstrap[i] + 1);
            if (candidate < seedShares) seedShares = candidate;
        }
        if (seedShares == 0 || seedShares == type(uint256).max) revert SupplyMismatch();
        for (uint256 i; i < 5; ++i) {
            deposited[i] = Math.mulDiv(seedShares, bootstrap[i] + 1, GENESIS_SUPPLY + 1, Math.Rounding.Ceil);
            if (deposited[i] == 0 || deposited[i] > acquired[i]) revert SupplyMismatch();
        }

        ICapacityValidation.ExecutionInputs memory inputs;
        inputs.seedLegEth = system.basketEth / 5;
        inputs.lpNativeBudget = system.lpNativeBudget;
        inputs.seedShares = seedShares;
        inputs.metfSupply = GENESIS_SUPPLY + seedShares;
        inputs.acquired = acquired;
        inputs.deposited = deposited;
        inputs.bootstrapReceived = bootstrap;
        for (uint256 i; i < 5; ++i) {
            inputs.liveVaultBalances[i] = bootstrap[i] + acquired[i];
        }
        ICapacityValidation.ExecutionResult memory execution =
            ICapacityValidation(system.validationLibrary).deriveExecution(inputs);
        if (execution.lpMetf > seedShares || execution.lpNative > system.lpNativeBudget) revert SupplyMismatch();

        IPoolManager manager = IPoolManager(system.poolManager);
        PoolKey memory key = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(system.metf),
            fee: LP_FEE_PIPS,
            tickSpacing: 60,
            hooks: IHooks(system.hook)
        });
        if (PoolId.unwrap(key.toId()) != system.canonicalPoolId) revert LivePolicyMismatch();
        (uint160 existingPrice,,,) = manager.getSlot0(key.toId());
        if (existingPrice != 0) revert PoolAlreadyInitialized();
        vm.prank(system.seed);
        int24 initializedTick = manager.initialize(key, execution.sqrtPriceX96);
        if (initializedTick != execution.initialTick) revert LivePolicyMismatch();
        (uint160 livePrice, int24 liveTick, uint24 protocolFee, uint24 liveLpFee) = manager.getSlot0(key.toId());
        if (
            livePrice != execution.sqrtPriceX96 || liveTick != execution.initialTick || protocolFee != 0
                || liveLpFee != LP_FEE_PIPS
        ) revert LivePolicyMismatch();

        uint256 finalSupply = GENESIS_SUPPLY + seedShares;
        uint256 lockBalance = seedShares + DEAD_START_SHARES - execution.lpMetf;
        if (IERC20(system.metf).totalSupply() != 0 || lockBalance >= finalSupply) revert SupplyMismatch();
        address vault = ICapacityMETF(system.metf).vault();
        vm.prank(vault);
        ICapacityMETF(system.metf).mint(address(this), finalSupply - lockBalance);
        vm.prank(vault);
        ICapacityMETF(system.metf).mint(system.lock, lockBalance);
        if (IERC20(system.metf).totalSupply() != finalSupply) revert SupplyMismatch();

        PoolModifyLiquidityTest modifyRouter = new PoolModifyLiquidityTest(manager);
        IERC20(system.metf).approve(address(modifyRouter), execution.lpMetf);
        modifyRouter.modifyLiquidity{value: execution.lpNative}(
            key,
            ModifyLiquidityParams({
                tickLower: TICK_LOWER,
                tickUpper: TICK_UPPER,
                liquidityDelta: int256(uint256(execution.liquidity)),
                salt: bytes32(0)
            }),
            bytes("")
        );
        IERC20(system.metf).approve(address(modifyRouter), 0);
        if (
            IERC20(system.metf).totalSupply() != finalSupply
                || IERC20(system.metf).balanceOf(system.lock) != lockBalance
                || seedShares + DEAD_START_SHARES != execution.lpMetf + lockBalance
        ) revert SupplyMismatch();
        result.seedShares = seedShares;
        result.finalSupply = finalSupply;
        result.lockBalance = lockBalance;
        result.execution = execution;
    }

    function _measureCanonicalQuote(System memory system, bool isBuy, uint256 nativeNotional)
        internal
        returns (QuoteResult memory result)
    {
        if (nativeNotional == 0 || nativeNotional > uint256(uint128(type(int128).max))) {
            revert InvalidInput();
        }
        IPoolManager manager = IPoolManager(system.poolManager);
        PoolKey memory key = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(system.metf),
            fee: LP_FEE_PIPS,
            tickSpacing: 60,
            hooks: IHooks(system.hook)
        });
        (uint160 sqrtPriceX96,, uint24 protocolFee, uint24 lpFee) = manager.getSlot0(key.toId());
        if (sqrtPriceX96 == 0 || protocolFee != 0 || lpFee != LP_FEE_PIPS) revert LivePolicyMismatch();
        PoolSwapTest swapRouter = new PoolSwapTest(manager);
        PoolSwapTest.TestSettings memory settings =
            PoolSwapTest.TestSettings({takeClaims: false, settleUsingBurn: false});
        address collector = ICapacityHook(system.hook).feeCollector();
        uint256 collectorBefore = collector.balance;
        result.isBuy = isBuy;
        result.nativeNotional = nativeNotional;

        BalanceDelta delta;
        if (isBuy) {
            result.inputAmount = nativeNotional;
            result.projectFee = Math.mulDiv(nativeNotional, PROJECT_FEE_BPS, BPS);
            result.poolSpecifiedInput = nativeNotional - result.projectFee;
            result.curveInput = Math.mulDiv(result.poolSpecifiedInput, PIPS - LP_FEE_PIPS, PIPS);
            result.lpFee = result.poolSpecifiedInput - result.curveInput;
            result.referenceOutput = _token1PerToken0(result.curveInput, sqrtPriceX96);
            delta = swapRouter.swap{value: nativeNotional}(
                key,
                SwapParams({
                    zeroForOne: true,
                    amountSpecified: -int256(nativeNotional),
                    sqrtPriceLimitX96: TickMath.MIN_SQRT_PRICE + 1
                }),
                settings,
                bytes("")
            );
            if (delta.amount0() != -int128(int256(nativeNotional)) || delta.amount1() <= 0) revert SwapFailed();
            result.grossOutput = uint256(uint128(delta.amount1()));
            result.netOutput = result.grossOutput;
            result.actualExcludingProjectFee = result.grossOutput;
        } else {
            uint256 idealCurveInput = Math.mulDiv(
                Math.mulDiv(nativeNotional, sqrtPriceX96, Q96, Math.Rounding.Ceil),
                sqrtPriceX96,
                Q96,
                Math.Rounding.Ceil
            );
            result.inputAmount = Math.mulDiv(idealCurveInput, PIPS, PIPS - LP_FEE_PIPS, Math.Rounding.Ceil);
            if (result.inputAmount > uint256(uint128(type(int128).max))) revert InvalidInput();
            result.poolSpecifiedInput = result.inputAmount;
            result.curveInput = Math.mulDiv(result.poolSpecifiedInput, PIPS - LP_FEE_PIPS, PIPS);
            result.lpFee = result.poolSpecifiedInput - result.curveInput;
            result.referenceOutput = _token0PerToken1(result.curveInput, sqrtPriceX96);
            IERC20(system.metf).approve(address(swapRouter), result.inputAmount);
            delta = swapRouter.swap(
                key,
                SwapParams({
                    zeroForOne: false,
                    amountSpecified: -int256(result.inputAmount),
                    sqrtPriceLimitX96: TickMath.MAX_SQRT_PRICE - 1
                }),
                settings,
                bytes("")
            );
            IERC20(system.metf).approve(address(swapRouter), 0);
            if (delta.amount1() != -int128(int256(result.inputAmount)) || delta.amount0() <= 0) revert SwapFailed();
            result.netOutput = uint256(uint128(delta.amount0()));
            result.projectFee = collector.balance - collectorBefore;
            result.grossOutput = result.netOutput + result.projectFee;
            if (result.projectFee != Math.mulDiv(result.grossOutput, PROJECT_FEE_BPS, BPS)) revert SwapFailed();
            result.actualExcludingProjectFee = result.grossOutput;
        }
        uint256 measuredProjectFee = collector.balance - collectorBefore;
        if (measuredProjectFee != result.projectFee) revert SwapFailed();
        if (result.referenceOutput < result.actualExcludingProjectFee) {
            result.referenceOutput = result.actualExcludingProjectFee;
        }
        result.impactBps = _impact(result.referenceOutput, result.actualExcludingProjectFee);
        // Bind the reported LP fee to v4's actual single active full-range step,
        // not to 30 bps of the native notional (SELL is denominated in mETF).
        if (
            result.lpFee != result.poolSpecifiedInput - Math.mulDiv(result.poolSpecifiedInput, PIPS - LP_FEE_PIPS, PIPS)
        ) revert SwapFailed();
    }

    function _binarySearchQuote(System memory system, uint256 lpNative, bool isBuy)
        internal
        returns (QuoteBoundary memory boundary)
    {
        uint256 low;
        uint256 ceiling = lpNative / 2;
        uint256 high = ceiling;
        _requireExact64BitSearchDomain(high);
        for (uint256 iteration; iteration < BINARY_ITERATIONS; ++iteration) {
            if (low == high) continue;
            uint256 middle = low + (high - low + 1) / 2;
            uint256 probe = vm.snapshotState();
            QuoteResult memory quote = _measureCanonicalQuote(system, isBuy, middle);
            if (!vm.revertToState(probe)) revert InvalidInput();
            if (quote.impactBps <= MAX_IMPACT_BPS) low = middle;
            else high = middle - 1;
        }
        if (low == 0) return boundary;

        uint256 passProbe = vm.snapshotState();
        QuoteResult memory lastPass = _measureCanonicalQuote(system, isBuy, low);
        if (!vm.revertToState(passProbe) || lastPass.impactBps > MAX_IMPACT_BPS) revert InvalidInput();
        boundary.lastPassNative = low;
        boundary.lastPassImpactBps = lastPass.impactBps;
        boundary.lastPassCandidatePassed = true;
        if (low < ceiling) {
            boundary.nextCandidateNative = low + 1;
            uint256 failProbe = vm.snapshotState();
            QuoteResult memory nextCandidate = _measureCanonicalQuote(system, isBuy, boundary.nextCandidateNative);
            if (!vm.revertToState(failProbe) || nextCandidate.impactBps <= MAX_IMPACT_BPS) revert InvalidInput();
            boundary.nextCandidateImpactBps = nextCandidate.impactBps;
            boundary.boundaryReason = "NEXT_CANDIDATE_FAILS_IMPACT";
        } else {
            boundary.boundaryReason = "LP_NATIVE_HALF_CEILING";
        }
    }

    function _simulationJson(
        string memory input,
        System memory system,
        TwalMetric[5] memory twals,
        RunResult memory result,
        uint256 snapshotBlock,
        bytes32 snapshotHash,
        uint256 snapshotTimestamp
    ) internal view returns (string memory) {
        return string.concat(
            '{"receiptType":"metf.phase0.capacity-fork-simulation",',
            '"schemaVersion":1,"status":"PASS","source":"forge-persistent-mainnet-fork",',
            '"chainId":4663,"snapshotBlock":',
            vm.toString(snapshotBlock),
            ',"snapshotBlockHash":"',
            vm.toString(snapshotHash),
            '","snapshotTimestamp":',
            vm.toString(snapshotTimestamp),
            ',"observedHeadBlock":',
            vm.toString(result.observedHeadBlock),
            ',"observedHeadTimestamp":',
            vm.toString(result.observedHeadTimestamp),
            ',"routeHash":"',
            vm.toString(system.routeHash),
            '","seedConfigHash":"',
            vm.toString(system.seedConfigHash),
            '","capacityPolicySha256":"',
            vm.parseJsonString(input, ".capacityPolicySha256"),
            '","routeCandidateSha256":"',
            vm.parseJsonString(input, ".routeCandidateSha256"),
            '","deploymentReceiptSha256":"',
            vm.parseJsonString(input, ".deploymentReceiptSha256"),
            '","admissionReceiptSha256":"',
            vm.parseJsonString(input, ".admissionReceiptSha256"),
            '","persistentFork":true,"cleanGit":true,"trancheCount":10,"binarySearchIterations":64,',
            '"livePolicy":',
            _livePolicyJson(system),
            ',"legs":',
            _legsJson(result.legs, twals),
            ',"quoteLadder":',
            _quotesJson(result.quotes),
            ',"maximumRecommendedOrders":',
            _maximumOrdersJson(result.maxBuy, result.maxSell, result.seed.execution.lpNative / 2),
            ',"supplySplit":',
            _supplyJson(result.seed, system),
            ',"reproduceCommand":"python3 -m scanner.metf.capacity --content-addressed-input release/capacity-request.json"}'
        );
    }

    function _livePolicyJson(System memory system) internal pure returns (string memory) {
        return string.concat(
            '{"deploymentFactory":"',
            vm.toString(system.deploymentFactory),
            '","genesisEscrow":"',
            vm.toString(system.genesis),
            '","liquiditySeedEscrow":"',
            vm.toString(system.seed),
            '","feeHook":"',
            vm.toString(system.hook),
            '","metf":"',
            vm.toString(system.metf),
            '","liquidityLock":"',
            vm.toString(system.lock),
            '","minExecutableTrancheWei":"',
            vm.toString(system.minExecutableTranche),
            '","minRaiseWei":"',
            vm.toString(system.minRaise),
            '","maxRaiseWei":"',
            vm.toString(system.maxRaise),
            '","perWalletCapWei":"',
            vm.toString(system.perWalletCap),
            '","basketEthWei":"',
            vm.toString(system.basketEth),
            '","lpNativeBudgetWei":"',
            vm.toString(system.lpNativeBudget),
            '","requiredFounderNotionalWei":"',
            vm.toString(system.founderNotional),
            '","routeHash":"',
            vm.toString(system.routeHash),
            '","seedConfigHash":"',
            vm.toString(system.seedConfigHash),
            '","projectFeeBps":100,"lpFeePips":3000,"canonicalPoolId":"',
            vm.toString(system.canonicalPoolId),
            '"}'
        );
    }

    function _legsJson(LegResult[5] memory legs, TwalMetric[5] memory twals)
        internal
        pure
        returns (string memory json)
    {
        json = "[";
        for (uint256 i; i < 5; ++i) {
            if (i != 0) json = string.concat(json, ",");
            json = string.concat(json, _legJson(i, legs[i], twals[i]));
        }
        json = string.concat(json, "]");
    }

    function _legJson(uint256 index, LegResult memory leg, TwalMetric memory twal)
        internal
        pure
        returns (string memory)
    {
        string[5] memory symbols = [string("CASHCAT"), "DIH", "ARROW", "MARIAN", "4663"];
        return string.concat(
            '{"index":',
            vm.toString(index),
            ',"symbol":"',
            symbols[index],
            '","capacityNetRaiseWei":"',
            vm.toString(leg.capacityNetRaise),
            '","capacityCandidatePassed":',
            leg.capacityCandidatePassed ? "true" : "false",
            ',"nextCandidateNetRaiseWei":"',
            vm.toString(leg.nextCandidateNetRaise),
            '","nextCandidatePassed":',
            leg.nextCandidatePassed ? "true" : "false",
            ',"boundaryReason":"',
            leg.boundaryReason,
            '","twal24hNativeWei":"',
            vm.toString(leg.twal24hNative),
            '","genesisLegInputWei":"',
            vm.toString(leg.genesisLegInput),
            '","founderLegInputWei":"',
            vm.toString(leg.founderLegInput),
            '","maxTrancheImpactBps":',
            vm.toString(leg.maxTrancheImpactBps),
            ',"founderLegImpactBps":',
            vm.toString(leg.founderLegImpactBps),
            ',"cumulativeImpactBps":',
            vm.toString(leg.cumulativeImpactBps),
            ',"trancheCount":10,"binarySearchIterations":64,"twalEvidenceSha256":',
            _stringArrayJson(twal.evidenceSha256),
            "}"
        );
    }

    function _quotesJson(QuoteResult[6] memory quotes) internal pure returns (string memory json) {
        json = "[";
        for (uint256 i; i < 6; ++i) {
            if (i != 0) json = string.concat(json, ",");
            json = string.concat(json, _quoteJson(quotes[i]));
        }
        json = string.concat(json, "]");
    }

    function _quoteJson(QuoteResult memory quote) internal pure returns (string memory) {
        string memory inputCurrency = quote.isBuy ? "NATIVE" : "METF";
        string memory outputCurrency = quote.isBuy ? "METF" : "NATIVE";
        return string.concat(
            '{"direction":"',
            quote.isBuy ? "BUY" : "SELL",
            '","nativeNotionalWei":"',
            vm.toString(quote.nativeNotional),
            '","inputCurrency":"',
            inputCurrency,
            '","inputAmount":"',
            vm.toString(quote.inputAmount),
            '","poolSpecifiedInput":"',
            vm.toString(quote.poolSpecifiedInput),
            '","feeExclusiveCurveInput":"',
            vm.toString(quote.curveInput),
            '","outputCurrency":"',
            outputCurrency,
            '","grossOutputAmount":"',
            vm.toString(quote.grossOutput),
            '","netOutputAmount":"',
            vm.toString(quote.netOutput),
            '","projectFeeNativeWei":"',
            vm.toString(quote.projectFee),
            '","lpFeeCurrency":"',
            inputCurrency,
            '","lpFeeAmount":"',
            vm.toString(quote.lpFee),
            '","feeExcludedReferenceOutput":"',
            vm.toString(quote.referenceOutput),
            '","actualOutputExcludingProjectFee":"',
            vm.toString(quote.actualExcludingProjectFee),
            '","priceImpactBps":',
            vm.toString(quote.impactBps),
            "}"
        );
    }

    function _maximumOrdersJson(QuoteBoundary memory buy, QuoteBoundary memory sell, uint256 searchCeiling)
        internal
        pure
        returns (string memory)
    {
        return string.concat(
            '{"searchCeilingNativeWei":"',
            vm.toString(searchCeiling),
            '","buy":',
            _quoteBoundaryJson(buy),
            ',"sell":',
            _quoteBoundaryJson(sell),
            ',"minimumBothDirectionsWei":"',
            vm.toString(Math.min(buy.lastPassNative, sell.lastPassNative)),
            '","binarySearchIterations":64}'
        );
    }

    function _quoteBoundaryJson(QuoteBoundary memory boundary) internal pure returns (string memory) {
        return string.concat(
            '{"lastPassNativeWei":"',
            vm.toString(boundary.lastPassNative),
            '","lastPassImpactBps":',
            vm.toString(boundary.lastPassImpactBps),
            ',"lastPassCandidatePassed":',
            boundary.lastPassCandidatePassed ? "true" : "false",
            ',"nextCandidateNativeWei":"',
            vm.toString(boundary.nextCandidateNative),
            '","nextCandidateImpactBps":',
            vm.toString(boundary.nextCandidateImpactBps),
            ',"nextCandidatePassed":',
            boundary.nextCandidatePassed ? "true" : "false",
            ',"boundaryReason":"',
            boundary.boundaryReason,
            '"}'
        );
    }

    function _supplyJson(SeedSimulation memory seed, System memory system) internal view returns (string memory) {
        return string.concat(
            '{"genesisSupply":"',
            vm.toString(GENESIS_SUPPLY),
            '","additionalCoveredLpMint":"',
            vm.toString(seed.seedShares),
            '","finalLaunchSupply":"',
            vm.toString(seed.finalSupply),
            '","positionMetf":"',
            vm.toString(seed.execution.lpMetf),
            '","lockBalanceMetf":"',
            vm.toString(seed.lockBalance),
            '","liquidFounderMetf":"0","liveTotalSupply":"',
            vm.toString(IERC20(system.metf).totalSupply()),
            '"}'
        );
    }

    function _stringArrayJson(string[] memory values) internal pure returns (string memory json) {
        json = "[";
        for (uint256 i; i < values.length; ++i) {
            if (i != 0) json = string.concat(json, ",");
            json = string.concat(json, '"', values[i], '"');
        }
        json = string.concat(json, "]");
    }

    function _readBoundArtifact(string memory input, string memory pathKey, string memory shaKey)
        internal
        view
        returns (string memory raw)
    {
        string memory path = vm.parseJsonString(input, pathKey);
        string memory expected = vm.parseJsonString(input, shaKey);
        raw = vm.readFile(string.concat("../", path));
        if (sha256(bytes(raw)) != _parseBareSha256(expected)) revert ArtifactHashMismatch();
    }

    function _parseBareSha256(string memory value) internal pure returns (bytes32 result) {
        bytes memory source = bytes(value);
        if (source.length != 64) revert InvalidInput();
        uint256 parsed;
        for (uint256 i; i < 64; ++i) {
            uint8 character = uint8(source[i]);
            uint8 nibble;
            if (character >= 48 && character <= 57) nibble = character - 48;
            else if (character >= 97 && character <= 102) nibble = character - 87;
            else revert InvalidInput();
            parsed = (parsed << 4) | nibble;
        }
        result = bytes32(parsed);
    }

    function _parseDecimal(string memory value) internal pure returns (uint256 parsed) {
        bytes memory source = bytes(value);
        if (source.length == 0 || (source.length > 1 && source[0] == "0")) revert InvalidInput();
        for (uint256 i; i < source.length; ++i) {
            uint8 character = uint8(source[i]);
            if (character < 48 || character > 57) revert InvalidInput();
            uint256 digit = character - 48;
            if (parsed > (type(uint256).max - digit) / 10) revert InvalidInput();
            parsed = parsed * 10 + digit;
        }
    }

    function _alignUp(uint256 value, uint256 unit) internal pure returns (uint256) {
        uint256 remainder = value % unit;
        return remainder == 0 ? value : value + unit - remainder;
    }

    function _alignDown(uint256 value, uint256 unit) internal pure returns (uint256) {
        return value - value % unit;
    }

    function _requireCodehash(address target, bytes32 expected) internal view {
        if (target == address(0) || expected == bytes32(0) || target.code.length == 0 || target.codehash != expected) {
            revert CodehashChanged();
        }
    }
}
