// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency, CurrencyLibrary} from "@uniswap/v4-core/src/types/Currency.sol";

import {BasketVault} from "../../src/BasketVault.sol";
import {METF} from "../../src/METF.sol";
import {LiquiditySeedEscrow} from "../../src/LiquiditySeedEscrow.sol";
import {
    MockSeedPermit2,
    MockSeedPoolManager,
    MockV4PositionManager,
    MockSeedGenesis,
    MockSeedHook,
    MockSeedZap,
    MockSeedBasketToken
} from "../mocks/MockV4PositionManager.sol";

contract SeedRealVaultIntegrationTest is Test {
    using PoolIdLibrary for PoolKey;

    uint256 internal constant Q128 = 1 << 128;
    uint256 internal constant BOOTSTRAP_PER_LEG = 1_000e18;
    uint256 internal constant DONATION_PER_LEG = 10_000e18;
    bytes32 internal constant ROUTES_HASH = keccak256("real-vault-five-routes");

    address internal founder = makeAddr("founder");
    address internal guardian = makeAddr("guardian");
    address internal setupAuthority = makeAddr("vault setup authority");
    address internal outsider = makeAddr("outsider");

    MockSeedBasketToken[5] internal basketTokens;
    address[5] internal basket;
    MockSeedPermit2 internal permit2;
    MockSeedPoolManager internal poolManager;
    MockV4PositionManager internal positionManager;
    BasketVault internal vault;
    METF internal metf;
    LiquiditySeedEscrow internal seed;
    MockSeedGenesis internal genesis;
    MockSeedHook internal hook;
    MockSeedZap internal zap;

    function setUp() public {
        for (uint256 i; i < 5; ++i) {
            basketTokens[i] = new MockSeedBasketToken(string.concat("Real Basket ", vm.toString(i)));
            basket[i] = address(basketTokens[i]);
        }
        permit2 = new MockSeedPermit2();
        poolManager = new MockSeedPoolManager();
        positionManager = new MockV4PositionManager(poolManager, permit2);

        uint256 nextNonce = vm.getNonce(address(this));
        address predictedMetf = vm.computeCreateAddress(address(this), nextNonce);
        address predictedSeed = vm.computeCreateAddress(address(this), nextNonce + 1);
        address predictedGenesis = vm.computeCreateAddress(address(this), nextNonce + 2);
        address predictedHook = vm.computeCreateAddress(address(this), nextNonce + 3);
        address predictedZap = vm.computeCreateAddress(address(this), nextNonce + 4);
        address predictedVault = vm.computeCreateAddress(address(this), nextNonce + 5);

        metf = new METF("Meme ETF", "mETF", predictedVault);
        seed = new LiquiditySeedEscrow(address(this), founder, address(positionManager));
        genesis = new MockSeedGenesis(founder);
        hook = new MockSeedHook(address(seed), address(poolManager), address(metf));
        hook.setCanonicalPoolId(PoolId.unwrap(_canonicalKey().toId()));
        zap = new MockSeedZap(predictedVault, address(metf), address(genesis), address(seed), ROUTES_HASH);
        vault = new BasketVault(
            basket,
            guardian,
            setupAuthority,
            _systemCommitment(
                predictedVault,
                address(metf),
                address(genesis),
                address(seed.lock()),
                address(positionManager),
                address(seed)
            )
        );

        assertEq(address(metf), predictedMetf);
        assertEq(address(seed), predictedSeed);
        assertEq(address(genesis), predictedGenesis);
        assertEq(address(hook), predictedHook);
        assertEq(address(zap), predictedZap);
        assertEq(address(vault), predictedVault);

        _configureSystem();
        _bootstrapFundAndEnterLiquidityPending();
    }

    function test_realVaultSeedPullCapSharesAccountingAndFinalize() public {
        uint256 supplyBefore = metf.totalSupply();
        uint256 expectedShares = Math.mulDiv(
            BOOTSTRAP_PER_LEG, supplyBefore + vault.VIRTUAL_SHARES(), BOOTSTRAP_PER_LEG + vault.VIRTUAL_ASSET()
        );

        uint256[5] memory attemptedSeedAmounts = _filled(1);
        vm.prank(outsider);
        vm.expectRevert(BasketVault.OnlyLiquiditySeedEscrow.selector);
        vault.seedMint(attemptedSeedAmounts, outsider);

        uint256[5] memory publicMintAmounts = _filled(1 ether);
        vm.prank(outsider);
        vm.expectRevert(BasketVault.WrongGenesisState.selector);
        vault.mint(publicMintAmounts, 0, outsider);

        vm.prank(address(genesis));
        assertTrue(metf.transfer(outsider, 1 ether));
        uint256[5] memory minimums;
        vm.prank(outsider);
        vm.expectRevert(BasketVault.WrongGenesisState.selector);
        vault.redeem(1 ether, minimums, outsider, outsider);

        vm.prank(outsider);
        uint256 tokenId = seed.seedAndLockAndFinalize();
        uint256 seedShares = metf.totalSupply() - supplyBefore;

        assertEq(tokenId, 1);
        assertEq(genesis.state(), 5);
        assertTrue(seed.seeded());
        assertTrue(vault.seedMinted());
        assertEq(seedShares, expectedShares);
        assertEq(metf.totalSupply(), supplyBefore + expectedShares);

        uint256 expectedNavX128;
        uint256 proportionalAmount = Math.mulDiv(
            seedShares,
            BOOTSTRAP_PER_LEG + vault.VIRTUAL_ASSET(),
            supplyBefore + vault.VIRTUAL_SHARES(),
            Math.Rounding.Ceil
        );
        uint256[5] memory expectedRates = _lopsidedRates();
        for (uint256 i; i < 5; ++i) {
            uint256 freshValue = Math.mulDiv(BOOTSTRAP_PER_LEG + expectedRates[i], 1 ether, expectedRates[i]);
            uint256 conservativeValue = Math.mulDiv(freshValue, 9_700, 10_000);
            expectedNavX128 += Math.mulDiv(conservativeValue, Q128, metf.totalSupply());
        }
        assertEq(seed.conservativeNavX128(), expectedNavX128);

        uint256[5] memory acquired = seed.lastAcquired();
        uint256[5] memory deposited = seed.lastDeposited();
        for (uint256 i; i < 5; ++i) {
            address token = address(basketTokens[i]);
            uint256 expectedVaultBalance = BOOTSTRAP_PER_LEG + DONATION_PER_LEG + acquired[i];
            assertEq(vault.bootstrapReceived(token), BOOTSTRAP_PER_LEG);
            assertEq(acquired[i], expectedRates[i]);
            assertEq(deposited[i], acquired[i]);
            assertLe(proportionalAmount, deposited[i]);
            if (i != 0) assertGt(deposited[i], proportionalAmount, "non-binding excess must remain deposited");
            assertEq(basketTokens[i].balanceOf(address(seed)), 0, "seed pull must be exact");
            assertEq(basketTokens[i].balanceOf(address(vault)), expectedVaultBalance);
            assertEq(vault.accountedBalance(token), expectedVaultBalance);
            assertEq(IERC20(token).allowance(address(seed), address(vault)), 0);
        }
    }

    function test_realVaultSeedRollbackRestoresSupplyAccountingAndOneShotFlag() public {
        uint256 supplyBefore = metf.totalSupply();
        positionManager.setFailModify(true);

        vm.expectRevert();
        seed.seedAndLockAndFinalize();

        assertFalse(seed.seeded());
        assertFalse(vault.seedMinted());
        assertEq(genesis.state(), 4);
        assertEq(metf.totalSupply(), supplyBefore);
        assertEq(seed.prefundedETH(), seed.requiredFounderNotional());
        assertFalse(poolManager.initialized());
        assertEq(positionManager.nextTokenId(), 1);
        for (uint256 i; i < 5; ++i) {
            address token = address(basketTokens[i]);
            assertEq(basketTokens[i].balanceOf(address(seed)), 0);
            assertEq(basketTokens[i].balanceOf(address(vault)), BOOTSTRAP_PER_LEG + DONATION_PER_LEG);
            assertEq(vault.accountedBalance(token), BOOTSTRAP_PER_LEG);
            assertEq(IERC20(token).allowance(address(seed), address(vault)), 0);
        }
    }

    function _configureSystem() internal {
        LiquiditySeedEscrow.SystemConfig memory system = LiquiditySeedEscrow.SystemConfig({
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
        LiquiditySeedEscrow.SeedPolicy memory policy =
            LiquiditySeedEscrow.SeedPolicy({basketEth: 5 ether, lpNativeBudget: 10 ether});
        seed.commitSeedConfig(system, policy);
        genesis.configure(
            address(vault),
            address(metf),
            address(zap),
            address(seed),
            address(seed.lock()),
            address(positionManager),
            seed.seedConfigHash(),
            seed.requiredFounderNotional()
        );
        seed.configureSystem();
        address liquidityLock = address(seed.lock());
        vm.prank(setupAuthority);
        vault.configureSystem(address(metf), address(genesis), liquidityLock);
        zap.finalizeRoutes();
    }

    function _bootstrapFundAndEnterLiquidityPending() internal {
        for (uint256 i; i < 5; ++i) {
            basketTokens[i].mint(address(genesis), BOOTSTRAP_PER_LEG);
            vm.prank(address(genesis));
            basketTokens[i].approve(address(vault), BOOTSTRAP_PER_LEG);
        }
        vm.prank(address(genesis));
        vault.bootstrap(_filled(BOOTSTRAP_PER_LEG));

        for (uint256 i; i < 5; ++i) {
            basketTokens[i].mint(address(vault), DONATION_PER_LEG);
        }
        zap.setTokensPerEth(_lopsidedRates());

        uint256 required = seed.requiredFounderNotional();
        vm.deal(founder, required);
        vm.prank(founder);
        seed.fund{value: required}();
        genesis.setGenesisOutcome(5 ether);
        genesis.setActiveFounderNotional(required);
        genesis.setLaunchDeadline(uint64(block.timestamp + 1 days));
        genesis.setState(4);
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

    function _filled(uint256 value) internal pure returns (uint256[5] memory values) {
        for (uint256 i; i < 5; ++i) {
            values[i] = value;
        }
    }

    function _lopsidedRates() internal pure returns (uint256[5] memory rates) {
        for (uint256 i; i < 5; ++i) {
            rates[i] = (i + 1) * BOOTSTRAP_PER_LEG;
        }
    }

    function _systemCommitment(
        address vault_,
        address metf_,
        address genesis_,
        address lock_,
        address positionManager_,
        address seedEscrow_
    ) internal view returns (bytes32) {
        bytes32 typehash = keccak256(
            "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
        );
        return keccak256(
            abi.encode(
                typehash,
                block.chainid,
                vault_,
                metf_,
                metf_.codehash,
                genesis_,
                genesis_.codehash,
                lock_,
                lock_.codehash,
                positionManager_,
                positionManager_.codehash,
                seedEscrow_,
                seedEscrow_.codehash
            )
        );
    }
}
