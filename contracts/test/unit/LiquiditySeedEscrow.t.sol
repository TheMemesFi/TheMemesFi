// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";

import {LiquiditySeedEscrow} from "../../src/LiquiditySeedEscrow.sol";
import {LiquidityLock} from "../../src/LiquidityLock.sol";
import {LiquiditySeedValidation} from "../../src/libraries/LiquiditySeedValidation.sol";
import {
    MockSeedPermit2,
    MockSeedPoolManager,
    MockV4PositionManager,
    MockSeedVault,
    MockSeedMETF,
    MockSeedGenesis,
    MockSeedHook,
    MockSeedZap,
    MockSeedBasketToken,
    ForceSeedEther
} from "../mocks/MockV4PositionManager.sol";

contract LiquiditySeedEscrowTest is Test {
    using PoolIdLibrary for PoolKey;

    uint256 internal constant GENESIS_SUPPLY = 1_000_000e18;
    uint256 internal constant TOKENS_PER_ETH = 1_000e18;
    uint256 internal constant DEFAULT_GENESIS_BUDGET = 5 ether;
    bytes32 internal constant ROUTES_HASH = keccak256("five-final-routes");

    address internal founder = makeAddr("founder");
    address internal outsider = makeAddr("outsider");

    MockSeedPermit2 internal permit2;
    MockSeedPoolManager internal poolManager;
    MockV4PositionManager internal positionManager;
    LiquiditySeedEscrow internal seed;
    LiquidityLock internal lock;
    MockSeedVault internal vault;
    MockSeedMETF internal metf;
    MockSeedGenesis internal genesis;
    MockSeedHook internal hook;
    MockSeedZap internal zap;
    MockSeedBasketToken[5] internal basketTokens;
    address[5] internal basket;
    LiquiditySeedEscrow.SystemConfig internal systemConfig;
    LiquiditySeedEscrow.SeedPolicy internal policy;

    function setUp() public {
        for (uint256 i; i < 5; ++i) {
            basketTokens[i] = new MockSeedBasketToken(string.concat("Basket", vm.toString(i)));
            basket[i] = address(basketTokens[i]);
        }
        vault = new MockSeedVault(basket);
        metf = new MockSeedMETF(address(vault));
        permit2 = new MockSeedPermit2();
        poolManager = new MockSeedPoolManager();
        positionManager = new MockV4PositionManager(poolManager, permit2);
        seed = new LiquiditySeedEscrow(address(this), founder, address(positionManager));
        lock = seed.lock();
        genesis = new MockSeedGenesis(founder);
        hook = new MockSeedHook(address(seed), address(poolManager), address(metf));
        hook.setCanonicalPoolId(PoolId.unwrap(_canonicalKey().toId()));
        zap = new MockSeedZap(address(vault), address(metf), address(genesis), address(seed), ROUTES_HASH);

        systemConfig = LiquiditySeedEscrow.SystemConfig({
            genesisEscrow: address(genesis),
            vault: address(vault),
            metf: address(metf),
            zap: address(zap),
            feeHook: address(hook),
            genesisEscrowCodehash: address(genesis).codehash,
            vaultCodehash: address(vault).codehash,
            metfCodehash: address(metf).codehash,
            zapCodehash: address(zap).codehash,
            feeHookCodehash: address(hook).codehash,
            routesHash: ROUTES_HASH
        });
        policy = LiquiditySeedEscrow.SeedPolicy({basketEth: 5 ether, lpNativeBudget: 10 ether});
        vm.deal(founder, 100 ether);
    }

    function test_constructorIsGraphIndependentAndDeploysBoundLock() public view {
        assertEq(seed.founder(), founder);
        assertEq(address(seed.positionManager()), address(positionManager));
        assertEq(address(seed.poolManager()), address(poolManager));
        assertEq(address(seed.permit2()), address(permit2));
        assertEq(lock.positionManager(), address(positionManager));
        assertEq(lock.seedEscrow(), address(seed));
        assertEq(seed.genesisEscrow(), address(0));
        assertEq(seed.seedConfigHash(), bytes32(0));
    }

    function test_runtimeStaysBelowEip170() public view {
        assertLt(address(seed).code.length, 24_576);
    }

    function test_commitThenGenesisThenConfigureErasesSetupAuthority() public {
        bytes32 preview = seed.previewSeedConfigHash(systemConfig, policy);
        seed.commitSeedConfig(systemConfig, policy);
        assertEq(seed.seedConfigHash(), preview);
        assertEq(seed.basketEth(), policy.basketEth);
        assertEq(seed.lpNativeBudget(), policy.lpNativeBudget);
        assertEq(seed.requiredFounderNotional(), policy.basketEth + policy.lpNativeBudget);

        _configureGenesis();
        seed.configureSystem();
        assertTrue(seed.systemConfigured());
        assertEq(seed.setupAuthority(), address(0));

        vm.expectRevert(LiquiditySeedEscrow.OnlySetupAuthority.selector);
        seed.configureSystem();
        vm.expectRevert(LiquiditySeedEscrow.OnlySetupAuthority.selector);
        seed.commitSeedConfig(systemConfig, policy);
    }

    function test_commitIsOneShotEvenBeforeSystemConfiguration() public {
        seed.commitSeedConfig(systemConfig, policy);
        vm.expectRevert(LiquiditySeedEscrow.SeedConfigAlreadyCommitted.selector);
        seed.commitSeedConfig(systemConfig, policy);
    }

    function test_commitRechecksConstructorDerivedInfrastructureCodehashes() public {
        vm.etch(address(positionManager), hex"00");
        vm.expectRevert(LiquiditySeedEscrow.CodehashChanged.selector);
        seed.commitSeedConfig(systemConfig, policy);
    }

    function test_seedHashBindsPolicyAndEverySystemField() public {
        bytes32 expected = seed.previewSeedConfigHash(systemConfig, policy);
        LiquiditySeedEscrow.SeedPolicy memory changedPolicy = policy;
        changedPolicy.basketEth += 5;
        assertNotEq(seed.previewSeedConfigHash(systemConfig, changedPolicy), expected, "basket eth");
        changedPolicy = policy;
        changedPolicy.lpNativeBudget += 1;
        assertNotEq(seed.previewSeedConfigHash(systemConfig, changedPolicy), expected, "lp budget");

        LiquiditySeedEscrow.SystemConfig memory changedSystem = systemConfig;
        changedSystem.genesisEscrow = outsider;
        assertNotEq(seed.previewSeedConfigHash(changedSystem, policy), expected, "genesis");
        changedSystem = systemConfig;
        changedSystem.vault = outsider;
        assertNotEq(seed.previewSeedConfigHash(changedSystem, policy), expected, "vault");
        changedSystem = systemConfig;
        changedSystem.metf = outsider;
        assertNotEq(seed.previewSeedConfigHash(changedSystem, policy), expected, "metf");
        changedSystem = systemConfig;
        changedSystem.zap = outsider;
        assertNotEq(seed.previewSeedConfigHash(changedSystem, policy), expected, "zap");
        changedSystem = systemConfig;
        changedSystem.feeHook = outsider;
        assertNotEq(seed.previewSeedConfigHash(changedSystem, policy), expected, "hook");
        changedSystem = systemConfig;
        changedSystem.routesHash = bytes32(uint256(1));
        assertNotEq(seed.previewSeedConfigHash(changedSystem, policy), expected, "routes");

        uint256 originalChainId = block.chainid;
        vm.chainId(originalChainId + 1);
        assertNotEq(seed.previewSeedConfigHash(systemConfig, policy), expected, "chain id");
        vm.chainId(originalChainId);

        LiquiditySeedEscrow otherSeed = new LiquiditySeedEscrow(address(this), founder, address(positionManager));
        assertNotEq(otherSeed.previewSeedConfigHash(systemConfig, policy), expected, "seed and lock");
    }

    function test_policyHashDoesNotBindStaleExecutionOutcomesOrCallerMinima() public {
        bytes32 policyHash = seed.previewSeedConfigHash(systemConfig, policy);
        genesis.setGenesisOutcome(20 ether);
        uint256[5] memory badRate = _filled(123e18);
        zap.setTokensPerEth(badRate);

        assertEq(seed.previewSeedConfigHash(systemConfig, policy), policyHash);
    }

    function test_minimumSeedOutputRoundsTinyGenesisBoundaryUpConservatively() public pure {
        uint256 minimum = LiquiditySeedValidation.minimumSeedOutput(1e12, 400_000, 0.2 ether);

        assertEq(minimum, 2);
    }

    function test_samePolicyOneVsTwentyEthActualRaiseDerivesCorrespondingPoolPrices() public {
        _readySystem();
        _fundExact();
        uint256 snapshot = vm.snapshotState();

        _bootstrapForBudget(1 ether);
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();
        uint160 oneEthPrice = poolManager.initializedSqrtPriceX96();

        assertTrue(vm.revertToState(snapshot));
        _bootstrapForBudget(20 ether);
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();
        uint160 twentyEthPrice = poolManager.initializedSqrtPriceX96();

        assertGt(oneEthPrice, twentyEthPrice);
    }

    function test_seedHashMatchesCanonicalTypedEncoding() public view {
        uint256 founderNotional = policy.basketEth + policy.lpNativeBudget;
        bytes32 codehashesHash = keccak256(
            abi.encode(
                keccak256(
                    "SeedCodehashes(bytes32 seedEscrowCodehash,bytes32 genesisEscrowCodehash,bytes32 vaultCodehash,bytes32 metfCodehash,bytes32 zapCodehash,bytes32 feeHookCodehash,bytes32 positionManagerCodehash,bytes32 poolManagerCodehash,bytes32 permit2Codehash,bytes32 liquidityLockCodehash)"
                ),
                address(seed).codehash,
                address(genesis).codehash,
                address(vault).codehash,
                address(metf).codehash,
                address(zap).codehash,
                address(hook).codehash,
                address(positionManager).codehash,
                address(poolManager).codehash,
                address(permit2).codehash,
                address(lock).codehash
            )
        );
        PoolKey memory key = _canonicalKey();
        bytes32 poolKeyHash = keccak256(
            abi.encode(
                keccak256(
                    "SeedPoolKey(address currency0,address currency1,uint24 fee,int24 tickSpacing,address hooks,bytes32 poolId)"
                ),
                address(0),
                address(metf),
                uint24(3_000),
                int24(60),
                address(hook),
                PoolId.unwrap(key.toId())
            )
        );
        bytes32 systemHash = _manualSystemHash(poolKeyHash, codehashesHash);
        bytes32 policyHash = keccak256(
            abi.encode(
                keccak256(
                    "SeedPolicy(uint256 basketEth,uint256 lpNativeBudget,uint256 founderNotional,uint16 maxSeedSlippageBps,uint16 valuationHaircutBps,uint24 lpFee,int24 tickSpacing,int24 tickLower,int24 tickUpper)"
                ),
                policy.basketEth,
                policy.lpNativeBudget,
                founderNotional,
                uint16(300),
                uint16(300),
                uint24(3_000),
                int24(60),
                int24(-887_220),
                int24(887_220)
            )
        );
        bytes32 expected = keccak256(
            abi.encode(keccak256("SeedConfig(bytes32 systemHash,bytes32 policyHash)"), systemHash, policyHash)
        );
        assertEq(seed.previewSeedConfigHash(systemConfig, policy), expected);
    }

    function test_commitRejectsInvalidPolicy() public {
        LiquiditySeedEscrow.SeedPolicy memory invalid = policy;
        invalid.basketEth = 0;
        vm.expectRevert(LiquiditySeedEscrow.InvalidSeedConfig.selector);
        seed.commitSeedConfig(systemConfig, invalid);

        invalid = policy;
        invalid.basketEth += 1;
        vm.expectRevert(LiquiditySeedEscrow.InvalidSeedConfig.selector);
        seed.commitSeedConfig(systemConfig, invalid);

        invalid = policy;
        invalid.lpNativeBudget = 0;
        vm.expectRevert(LiquiditySeedEscrow.InvalidSeedConfig.selector);
        seed.commitSeedConfig(systemConfig, invalid);

        invalid = policy;
        invalid.lpNativeBudget = uint256(uint128(type(int128).max)) + 1;
        vm.expectRevert(LiquiditySeedEscrow.InvalidSeedConfig.selector);
        seed.commitSeedConfig(systemConfig, invalid);
    }

    function test_founderCanFundAndUnfundOnlyTrackedEthBeforeOpen() public {
        _readySystem();
        vm.prank(founder);
        seed.fund{value: 2 ether}();
        new ForceSeedEther{value: 3 ether}().force(payable(address(seed)));
        assertEq(seed.prefundedETH(), 2 ether);
        assertEq(address(seed).balance, 5 ether);

        vm.expectRevert(LiquiditySeedEscrow.DirectEthUnsupported.selector);
        payable(address(seed)).transfer(1);
        vm.prank(outsider);
        vm.expectRevert(LiquiditySeedEscrow.OnlyFounder.selector);
        seed.unfundFounderSeed(founder);

        uint256 founderBefore = founder.balance;
        vm.prank(founder);
        assertEq(seed.unfundFounderSeed(founder), 2 ether);
        assertEq(founder.balance - founderBefore, 2 ether);
        assertEq(seed.prefundedETH(), 0);
        assertEq(address(seed).balance, 3 ether, "forced eth stays");
    }

    function test_fundingIsCappedAtExactSignedNotionalAndClosesAtOpen() public {
        _readySystem();
        _fundExact();
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.InvalidFunding.selector);
        seed.fund{value: 1}();

        genesis.setState(1);
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.WrongGenesisState.selector);
        seed.unfundFounderSeed(founder);
    }

    function test_runtimeGraphAndCodehashDriftFailClosedBeforeFunding() public {
        _readySystem();
        vault.configure(address(metf), address(genesis), address(lock), address(positionManager), outsider);
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.InvalidSystem.selector);
        seed.fund{value: 1}();

        vault.configure(address(metf), address(genesis), address(lock), address(positionManager), address(seed));
        vm.etch(address(zap), hex"00");
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.CodehashChanged.selector);
        seed.fund{value: 1}();
    }

    function test_permissionlessSeedDerivesMintsInitializesLocksAndFinalizesAtomically() public {
        _prepareLiquidityPending();
        uint256 forcedEth = 7 ether;
        new ForceSeedEther{value: forcedEth}().force(payable(address(seed)));
        vault.mintMetf(address(seed), 19);
        vault.mintMetf(address(lock), 23);
        vm.deal(address(positionManager), 29);
        for (uint256 i; i < 5; ++i) {
            basketTokens[i].mint(address(seed), i + 1);
        }

        uint256 supplyBefore = metf.totalSupply();
        uint256 seedMetfBefore = metf.balanceOf(address(seed));
        uint256 lockMetfBefore = metf.balanceOf(address(lock));
        vm.prank(outsider);
        uint256 tokenId = seed.seedAndLockAndFinalize();
        uint256 seedShares = metf.totalSupply() - supplyBefore;

        assertEq(tokenId, 1);
        assertEq(seed.positionTokenId(), tokenId);
        assertTrue(seed.seeded());
        assertGt(seed.sqrtPriceX96(), 0);
        assertGt(seed.liquidity(), 0);
        assertEq(seed.prefundedETH(), policy.lpNativeBudget - seed.lpNative());
        assertEq(address(seed).balance, forcedEth + seed.prefundedETH());
        assertEq(genesis.state(), 5);
        assertEq(genesis.finalizedTokenId(), tokenId);
        assertEq(IERC721(address(positionManager)).ownerOf(tokenId), address(lock));
        assertEq(lock.lockedTokenId(), tokenId);
        assertEq(poolManager.initializeSender(), address(seed));
        assertEq(poolManager.initializedSqrtPriceX96(), seed.sqrtPriceX96());
        assertEq(address(positionManager).balance, 29, "pre-existing PM ETH untouched");
        assertEq(address(poolManager).balance, seed.lpNative());
        assertEq(metf.balanceOf(address(seed)), seedMetfBefore, "pre-existing mETF untouched");
        assertEq(metf.balanceOf(address(lock)), lockMetfBefore + seedShares - seed.lpMetf());
        assertEq(metf.balanceOf(address(poolManager)), seed.lpMetf());
        assertEq(metf.allowance(address(seed), address(permit2)), 0);
        (uint160 permitAmount,,) = permit2.allowance(address(seed), address(metf), address(positionManager));
        assertEq(permitAmount, 0);
        assertEq(positionManager.lastActions(), hex"020d");

        uint256[5] memory acquired = seed.lastAcquired();
        uint256[5] memory deposited = seed.lastDeposited();
        uint256[5] memory minimums = seed.lastMinTokenOut();
        for (uint256 i; i < 5; ++i) {
            assertEq(acquired[i], TOKENS_PER_ETH);
            assertEq(deposited[i], acquired[i]);
            assertEq(minimums[i], 970e18);
            assertEq(basketTokens[i].balanceOf(address(seed)), i + 1, "seed assets transient");
        }
    }

    function test_staleAdverseFreshOutputsRevertBeforeAnySeedStatePersists() public {
        _prepareLiquidityPending();
        zap.setTokensPerEth(_filled(969e18));

        vm.expectRevert();
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_positiveDonationBeforeBootstrapDoesNotInflateDerivedPrice() public {
        _readySystem();
        _fundExact();
        uint256 snapshot = vm.snapshotState();

        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();
        uint160 baseline = seed.sqrtPriceX96();

        assertTrue(vm.revertToState(snapshot));
        for (uint256 i; i < 5; ++i) {
            basketTokens[i].mint(address(vault), 1_000_000e18);
        }
        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();

        assertEq(seed.sqrtPriceX96(), baseline);
    }

    function test_positiveDonationAfterBootstrapDoesNotInflateDerivedPrice() public {
        _readySystem();
        _fundExact();
        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        uint256 snapshot = vm.snapshotState();

        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();
        uint160 baseline = seed.sqrtPriceX96();

        assertTrue(vm.revertToState(snapshot));
        for (uint256 i; i < 5; ++i) {
            basketTokens[i].mint(address(vault), 1_000_000e18);
        }
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();

        assertEq(seed.sqrtPriceX96(), baseline);
    }

    function test_negativeRebaseIsReflectedConservativelyWithoutBlockingSeed() public {
        _readySystem();
        _fundExact();
        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        uint256 snapshot = vm.snapshotState();

        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();
        uint160 baseline = seed.sqrtPriceX96();

        assertTrue(vm.revertToState(snapshot));
        for (uint256 i; i < 5; ++i) {
            basketTokens[i].burn(address(vault), 500e18);
        }
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();

        assertGt(seed.sqrtPriceX96(), baseline, "lower NAV means more mETF per native");
    }

    function test_deferredUnitsAreIncludedInEveryLegDenominator() public {
        _readySystem();
        _fundExact();
        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        uint256 snapshot = vm.snapshotState();

        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();
        uint160 baseline = seed.sqrtPriceX96();

        assertTrue(vm.revertToState(snapshot));
        vault.setDeferredUnits(_filled(GENESIS_SUPPLY / 2));
        _setLiquidityPendingState();
        seed.seedAndLockAndFinalize();

        assertGt(seed.sqrtPriceX96(), baseline);
    }

    function test_seedBasketFailureRollsBackEveryStateChange() public {
        _prepareLiquidityPending();
        zap.setFailSeedBasket(true);
        vm.expectRevert();
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_poolInitializationFailureRollsBackEveryStateChange() public {
        _prepareLiquidityPending();
        poolManager.setFailInitialize(true);
        vm.expectRevert();
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_positionMintFailureRollsBackInitializationAndSeedMint() public {
        _prepareLiquidityPending();
        positionManager.setFailModify(true);
        vm.expectRevert();
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_wrongPositionRangeRollsBackEverything() public {
        _prepareLiquidityPending();
        positionManager.setCorruptPosition(true);
        vm.expectRevert(LiquiditySeedEscrow.InvalidPosition.selector);
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_genesisFinalizeFailureRollsBackNftLockPoolAndMint() public {
        _prepareLiquidityPending();
        genesis.setFailFinalize(true);
        vm.expectRevert();
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_seedRejectsInvalidGenesisBudgetAndUnderfunding() public {
        _readySystem();
        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        uint256 required = seed.requiredFounderNotional();
        vm.prank(founder);
        seed.fund{value: required - 1}();
        _setLiquidityPendingState();
        vm.expectRevert(LiquiditySeedEscrow.InvalidFunding.selector);
        seed.seedAndLockAndFinalize();

        genesis.setState(0);
        vm.prank(founder);
        seed.fund{value: 1}();
        genesis.setGenesisOutcome(DEFAULT_GENESIS_BUDGET + 1);
        _setLiquidityPendingState();
        vm.expectRevert(LiquiditySeedEscrow.InvalidSeedConfig.selector);
        seed.seedAndLockAndFinalize();
    }

    function test_seedRejectsExpiredDeadlineAndMismatchedActiveFounderNotional() public {
        _prepareLiquidityPending();
        genesis.setActiveFounderNotional(seed.requiredFounderNotional() - 1);
        vm.expectRevert(LiquiditySeedEscrow.InvalidFunding.selector);
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();

        genesis.setActiveFounderNotional(seed.requiredFounderNotional());
        genesis.setLaunchDeadline(uint64(block.timestamp));
        vm.expectRevert(LiquiditySeedEscrow.WrongGenesisState.selector);
        seed.seedAndLockAndFinalize();
        _assertSeedRolledBack();
    }

    function test_unusedNativeHasNoRecoveryPathAfterSuccessfulFinalization() public {
        _prepareLiquidityPending();
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.WrongGenesisState.selector);
        seed.recoverFounderSeed(founder);

        seed.seedAndLockAndFinalize();
        uint256 remainder = seed.prefundedETH();
        assertGt(remainder, 0);
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.WrongGenesisState.selector);
        seed.recoverFounderSeed(founder);
        assertEq(seed.prefundedETH(), remainder);
    }

    function test_terminalRecoveryIsFounderOnlyExactAndNeverSweepsForcedEth() public {
        _readySystem();
        _fundExact();
        new ForceSeedEther{value: 4 ether}().force(payable(address(seed)));
        genesis.setState(6);

        vm.prank(outsider);
        vm.expectRevert(LiquiditySeedEscrow.OnlyFounder.selector);
        seed.recoverFounderSeed(founder);
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.InvalidReceiver.selector);
        seed.recoverFounderSeed(outsider);

        uint256 tracked = seed.prefundedETH();
        uint256 founderBefore = founder.balance;
        vm.prank(founder);
        assertEq(seed.recoverFounderSeed(founder), tracked);
        assertEq(founder.balance - founderBefore, tracked);
        assertEq(address(seed).balance, 4 ether);
        assertEq(seed.prefundedETH(), 0);
    }

    function test_recoveryStateReturnsOnlyTrackedSeedToFounder() public {
        _readySystem();
        _fundExact();
        new ForceSeedEther{value: 4 ether}().force(payable(address(seed)));
        genesis.setState(7);

        uint256 tracked = seed.prefundedETH();
        uint256 founderBefore = founder.balance;
        vm.prank(founder);
        assertEq(seed.recoverFounderSeed(founder), tracked);
        assertEq(founder.balance - founderBefore, tracked);
        assertEq(address(seed).balance, 4 ether);
        assertEq(seed.prefundedETH(), 0);
    }

    function _readySystem() internal {
        seed.commitSeedConfig(systemConfig, policy);
        _configureGenesis();
        seed.configureSystem();
        vault.configure(address(metf), address(genesis), address(lock), address(positionManager), address(seed));
        zap.finalizeRoutes();
    }

    function _configureGenesis() internal {
        genesis.configure(
            address(vault),
            address(metf),
            address(zap),
            address(seed),
            address(lock),
            address(positionManager),
            seed.seedConfigHash(),
            seed.requiredFounderNotional()
        );
    }

    function _fundExact() internal {
        uint256 required = seed.requiredFounderNotional();
        vm.prank(founder);
        seed.fund{value: required}();
    }

    function _bootstrapForBudget(uint256 genesisBudget) internal {
        uint256 perLegEth = genesisBudget / 5;
        uint256[5] memory bootstrapAmounts = _filled(perLegEth * TOKENS_PER_ETH / 1 ether);
        vault.initializeBootstrap(bootstrapAmounts, GENESIS_SUPPLY, address(genesis));
        genesis.setGenesisOutcome(genesisBudget);
    }

    function _setLiquidityPendingState() internal {
        genesis.setState(4);
        genesis.setActiveFounderNotional(seed.requiredFounderNotional());
        genesis.setLaunchDeadline(uint64(block.timestamp + 1 days));
    }

    function _prepareLiquidityPending() internal {
        _readySystem();
        _fundExact();
        _bootstrapForBudget(DEFAULT_GENESIS_BUDGET);
        _setLiquidityPendingState();
    }

    function _assertSeedRolledBack() internal view {
        assertFalse(seed.seeded());
        assertEq(seed.prefundedETH(), seed.requiredFounderNotional());
        assertEq(genesis.state(), 4);
        assertEq(genesis.finalizedTokenId(), 0);
        assertFalse(poolManager.initialized());
        assertEq(positionManager.nextTokenId(), 1);
        assertEq(lock.lockedTokenId(), 0);
        assertEq(metf.totalSupply(), GENESIS_SUPPLY);
        assertFalse(vault.seedMinted());
        for (uint256 i; i < 5; ++i) {
            assertEq(basketTokens[i].balanceOf(address(vault)), TOKENS_PER_ETH);
        }
    }

    function _filled(uint256 value) internal pure returns (uint256[5] memory values) {
        for (uint256 i; i < 5; ++i) {
            values[i] = value;
        }
    }

    function _canonicalKey() internal view returns (PoolKey memory key) {
        key = PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(address(metf)),
            fee: 3_000,
            tickSpacing: 60,
            hooks: IHooks(address(hook))
        });
    }

    function _manualSystemHash(bytes32 poolKeyHash, bytes32 codehashesHash) internal view returns (bytes32 hash) {
        bytes32[16] memory fields;
        fields[0] = keccak256(
            "SeedSystem(uint256 chainId,address seedEscrow,address founder,address genesisEscrow,address vault,address metf,address zap,address feeHook,address positionManager,address poolManager,address permit2,address liquidityLock,bytes32 routesHash,bytes32 poolKeyHash,bytes32 codehashesHash)"
        );
        fields[1] = bytes32(block.chainid);
        fields[2] = bytes32(uint256(uint160(address(seed))));
        fields[3] = bytes32(uint256(uint160(founder)));
        fields[4] = bytes32(uint256(uint160(address(genesis))));
        fields[5] = bytes32(uint256(uint160(address(vault))));
        fields[6] = bytes32(uint256(uint160(address(metf))));
        fields[7] = bytes32(uint256(uint160(address(zap))));
        fields[8] = bytes32(uint256(uint160(address(hook))));
        fields[9] = bytes32(uint256(uint160(address(positionManager))));
        fields[10] = bytes32(uint256(uint160(address(poolManager))));
        fields[11] = bytes32(uint256(uint160(address(permit2))));
        fields[12] = bytes32(uint256(uint160(address(lock))));
        fields[13] = ROUTES_HASH;
        fields[14] = poolKeyHash;
        fields[15] = codehashesHash;
        assembly ("memory-safe") {
            hash := keccak256(fields, 0x200)
        }
    }
}
