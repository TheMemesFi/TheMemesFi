// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PositionInfo, PositionInfoLibrary} from "@uniswap/v4-periphery/src/libraries/PositionInfoLibrary.sol";
import {PositionManager} from "@uniswap/v4-periphery/src/PositionManager.sol";
import {PositionDescriptor} from "@uniswap/v4-periphery/src/PositionDescriptor.sol";
import {PosmTestSetup} from "@uniswap/v4-periphery/test/shared/PosmTestSetup.sol";
import {HookMiner} from "@uniswap/v4-periphery/test/shared/HookMiner.sol";

import {LiquiditySeedEscrow} from "../../src/LiquiditySeedEscrow.sol";
import {LiquidityLock} from "../../src/LiquidityLock.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";
import {FeeHook} from "../../src/FeeHook.sol";
import {
    MockSeedVault,
    MockSeedMETF,
    MockSeedGenesis,
    MockSeedZap,
    MockSeedBasketToken,
    ForceSeedEther
} from "../mocks/MockV4PositionManager.sol";

contract SeedLockFinalizeIntegrationTest is PosmTestSetup {
    using PoolIdLibrary for PoolKey;
    using PositionInfoLibrary for PositionInfo;
    using StateLibrary for *;

    // These type references force Foundry to produce the artifacts used by PosmTestSetup's deployment helper.
    PositionManager private _positionManagerArtifact;
    PositionDescriptor private _positionDescriptorArtifact;

    uint160 internal constant REQUIRED_HOOK_FLAGS = Hooks.BEFORE_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.AFTER_SWAP_FLAG | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG;
    uint256 internal constant Q128 = 1 << 128;
    uint256 internal constant GENESIS_SUPPLY = 1_000_000e18;
    uint256 internal constant TOKENS_PER_ETH = 1_000e18;
    bytes32 internal constant ROUTES_HASH = keccak256("real-v4-five-routes");

    address internal founder = makeAddr("founder");
    address internal caller = makeAddr("permissionless caller");
    MockSeedVault internal vault;
    MockSeedMETF internal metf;
    LiquiditySeedEscrow internal seed;
    LiquidityLock internal lock;
    MockSeedGenesis internal genesis;
    MockSeedZap internal zap;
    FeeCollector internal collector;
    FeeHook internal feeHook;
    MockSeedBasketToken[5] internal basketTokens;
    address[5] internal basket;

    function setUp() public {
        deployFreshManagerAndRouters();
        deployPosm(manager);
        for (uint256 i; i < 5; ++i) {
            basketTokens[i] = new MockSeedBasketToken(string.concat("Basket", vm.toString(i)));
            basket[i] = address(basketTokens[i]);
        }
        vault = new MockSeedVault(basket);
        metf = new MockSeedMETF(address(vault));
        seed = new LiquiditySeedEscrow(address(this), founder, address(lpm));
        lock = seed.lock();
        genesis = new MockSeedGenesis(founder);
        collector = new FeeCollector(makeAddr("fee recipient"), address(this));
        feeHook = _deployRealFeeHook();
        zap = new MockSeedZap(address(vault), address(metf), address(genesis), address(seed), ROUTES_HASH);
        collector.configureSources(address(zap), address(feeHook), address(genesis));
        collector.finalizeSources();

        _configureSeedSystem();
        _bootstrapAndFund();
    }

    function _configureSeedSystem() internal {
        LiquiditySeedEscrow.SystemConfig memory system = LiquiditySeedEscrow.SystemConfig({
            genesisEscrow: address(genesis),
            vault: address(vault),
            metf: address(metf),
            zap: address(zap),
            feeHook: address(feeHook),
            genesisEscrowCodehash: address(genesis).codehash,
            vaultCodehash: address(vault).codehash,
            metfCodehash: address(metf).codehash,
            zapCodehash: address(zap).codehash,
            feeHookCodehash: address(feeHook).codehash,
            routesHash: ROUTES_HASH
        });
        LiquiditySeedEscrow.SeedPolicy memory config =
            LiquiditySeedEscrow.SeedPolicy({basketEth: 5 ether, lpNativeBudget: 10 ether});

        seed.commitSeedConfig(system, config);
        genesis.configure(
            address(vault),
            address(metf),
            address(zap),
            address(seed),
            address(lock),
            address(lpm),
            seed.seedConfigHash(),
            seed.requiredFounderNotional()
        );
        seed.configureSystem();
        vault.configure(address(metf), address(genesis), address(lock), address(lpm), address(seed));
        zap.finalizeRoutes();
    }

    function _bootstrapAndFund() internal {
        uint256[5] memory bootstrapAmounts;
        for (uint256 i; i < 5; ++i) {
            bootstrapAmounts[i] = TOKENS_PER_ETH;
        }
        vault.initializeBootstrap(bootstrapAmounts, GENESIS_SUPPLY, address(genesis));
        genesis.setGenesisOutcome(5 ether);

        uint256 required = seed.requiredFounderNotional();
        vm.deal(founder, required);
        vm.prank(founder);
        seed.fund{value: required}();
        genesis.setState(4);
        genesis.setActiveFounderNotional(required);
        genesis.setLaunchDeadline(uint64(block.timestamp + 1 days));
    }

    function test_realV4PoolPositionSettlementLockAndFinalizeAreAtomic() public {
        uint256 expectedTokenId = lpm.nextTokenId();
        uint256 forcedEth = 3 ether;
        new ForceSeedEther{value: forcedEth}().force(payable(address(seed)));
        vault.mintMetf(address(seed), 111e18);
        uint256 forcedMetf = metf.balanceOf(address(seed));
        for (uint256 i; i < 5; ++i) {
            basketTokens[i].mint(address(seed), (i + 1) * 1e18);
        }

        vm.prank(caller);
        uint256 tokenId = seed.seedAndLockAndFinalize();
        PoolKey memory expectedKey = _expectedPoolKey();

        _assertPoolSlot(expectedKey);
        _assertPositionAndLock(expectedKey, tokenId, expectedTokenId);
        _assertSettlementAndForeignBalances(forcedEth, forcedMetf);
        _assertImmediateBuyAgainstConservativeNav(expectedKey);
        _assertImmediateSellAgainstConservativeNav(expectedKey);
        _assertFinalizedHasNoNativeRecovery(forcedEth, forcedMetf);
    }

    function _expectedPoolKey() internal view returns (PoolKey memory) {
        return PoolKey({
            currency0: CurrencyLibrary.ADDRESS_ZERO,
            currency1: Currency.wrap(address(metf)),
            fee: 3_000,
            tickSpacing: 60,
            hooks: IHooks(address(feeHook))
        });
    }

    function _assertPoolSlot(PoolKey memory expectedKey) internal view {
        (uint160 initializedPrice, int24 initializedTick,, uint24 lpFee) = manager.getSlot0(expectedKey.toId());
        assertEq(initializedPrice, seed.sqrtPriceX96());
        assertEq(initializedTick, seed.initialTick());
        assertEq(lpFee, 3_000);
    }

    function _assertPositionAndLock(PoolKey memory expectedKey, uint256 tokenId, uint256 expectedTokenId)
        internal
        view
    {
        (PoolKey memory storedKey, PositionInfo info) = lpm.getPoolAndPositionInfo(tokenId);
        assertEq(tokenId, expectedTokenId);
        assertEq(Currency.unwrap(storedKey.currency0), Currency.unwrap(expectedKey.currency0));
        assertEq(Currency.unwrap(storedKey.currency1), Currency.unwrap(expectedKey.currency1));
        assertEq(storedKey.fee, expectedKey.fee);
        assertEq(storedKey.tickSpacing, expectedKey.tickSpacing);
        assertEq(address(storedKey.hooks), address(expectedKey.hooks));
        assertEq(info.tickLower(), seed.TICK_LOWER());
        assertEq(info.tickUpper(), seed.TICK_UPPER());
        assertEq(lpm.getPositionLiquidity(tokenId), seed.liquidity());
        assertEq(IERC721(address(lpm)).ownerOf(tokenId), address(lock));
        assertEq(lock.lockedTokenId(), tokenId);
        assertEq(genesis.state(), 5);
        assertEq(genesis.finalizedTokenId(), tokenId);
    }

    function _assertSettlementAndForeignBalances(uint256 forcedEth, uint256 forcedMetf) internal view {
        assertEq(address(seed).balance, forcedEth + seed.prefundedETH());
        assertEq(address(lpm).balance, 0);
        assertEq(address(manager).balance, seed.lpNative());
        assertEq(metf.balanceOf(address(manager)), seed.lpMetf());
        assertEq(metf.balanceOf(address(seed)), forcedMetf);
        for (uint256 i; i < 5; ++i) {
            assertEq(basketTokens[i].balanceOf(address(seed)), (i + 1) * 1e18);
        }
        assertEq(metf.allowance(address(seed), address(permit2)), 0);
        (uint160 permitAmount,,) = permit2.allowance(address(seed), address(metf), address(lpm));
        assertEq(permitAmount, 0);
    }

    function _assertImmediateBuyAgainstConservativeNav(PoolKey memory expectedKey) internal {
        uint256 snapshot = vm.snapshotState();
        uint256 grossBuy = 0.01 ether;
        vm.deal(address(this), grossBuy);
        BalanceDelta buyDelta = swapNativeInput(expectedKey, true, -int256(grossBuy), ZERO_BYTES, grossBuy);
        uint256 metfOut = uint256(uint128(buyDelta.amount1()));
        assertGt(metfOut, 0);
        assertGe(grossBuy * Q128 / metfOut, seed.conservativeNavX128());
        assertTrue(vm.revertToState(snapshot));
    }

    function _assertImmediateSellAgainstConservativeNav(PoolKey memory expectedKey) internal {
        uint256 snapshot = vm.snapshotState();
        uint256 sellAmount = 100e18;
        vault.mintMetf(address(this), sellAmount);
        metf.approve(address(swapRouter), sellAmount);
        BalanceDelta sellDelta = swap(expectedKey, false, -int256(sellAmount), ZERO_BYTES);
        uint256 nativeOut = uint256(uint128(sellDelta.amount0()));
        assertGt(nativeOut, 0);
        assertLe(nativeOut * Q128 / sellAmount, seed.conservativeNavX128());
        assertTrue(vm.revertToState(snapshot));
    }

    function _assertFinalizedHasNoNativeRecovery(uint256 forcedEth, uint256 forcedMetf) internal {
        vm.prank(caller);
        vm.expectRevert(LiquiditySeedEscrow.OnlyFounder.selector);
        seed.recoverFounderSeed(founder);
        uint256 trackedRemainder = seed.prefundedETH();
        assertGt(trackedRemainder, 0);
        vm.prank(founder);
        vm.expectRevert(LiquiditySeedEscrow.WrongGenesisState.selector);
        seed.recoverFounderSeed(founder);
        assertEq(seed.prefundedETH(), trackedRemainder);
        assertEq(address(seed).balance, forcedEth + trackedRemainder);
        assertEq(metf.balanceOf(address(seed)), forcedMetf);
    }

    function _deployRealFeeHook() internal returns (FeeHook deployed) {
        Currency metfCurrency = Currency.wrap(address(metf));
        bytes memory args = abi.encode(manager, metfCurrency, collector, address(seed), address(this));
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), REQUIRED_HOOK_FLAGS, type(FeeHook).creationCode, args);
        deployed = new FeeHook{salt: salt}(manager, metfCurrency, collector, address(seed), address(this));
        assertEq(address(deployed), expected);
    }
}
