// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {GenesisEscrow} from "../../src/GenesisEscrow.sol";
import {CapacityReceipt} from "../../src/libraries/CapacityReceipt.sol";
import {
    GenesisTokenMock,
    GenesisMetfMock,
    GenesisVaultMock,
    GenesisV3PoolMock,
    GenesisV2PoolMock,
    GenesisZapMock,
    GenesisFeeCollectorMock,
    GenesisHookMock,
    GenesisPositionManagerMock,
    GenesisLockMock,
    GenesisSeedMock,
    ForceETH
} from "./GenesisSystemMocks.sol";

interface IGenesisEscrow {
    enum State {
        Configured,
        Open,
        Committed,
        Executing,
        LiquidityPending,
        Finalized,
        Refund,
        Recovery
    }

    struct SystemConfig {
        address vault;
        address metf;
        address zap;
        address feeCollector;
        address hook;
        address liquiditySeedEscrow;
        address liquidityLock;
        address positionManager;
        bytes32 vaultCodehash;
        bytes32 metfCodehash;
        bytes32 zapCodehash;
        bytes32 feeCollectorCodehash;
        bytes32 hookCodehash;
        bytes32 liquiditySeedEscrowCodehash;
        bytes32 liquidityLockCodehash;
        bytes32 positionManagerCodehash;
        bytes32 routesHash;
        bytes32 seedConfigHash;
    }

    function configureSystem(SystemConfig calldata config) external;
    function open(CapacityReceipt.CapacityReceiptData calldata receipt, bytes calldata signature) external;
    function deposit() external payable;
    function withdraw(uint256 amount) external;
    function checkpointV2Start() external;
    function checkpointV2End() external;
    function commit(CapacityReceipt.CapacityReceiptData calldata receipt, bytes calldata signature) external;
    function commitTranche(bytes32 commitment) external;
    function executeTranche(uint256 amount, uint256[5] calldata minOut, bytes32 salt) external;
    function expireTranche() external;
    function enterRefund() external;
    function enterRecovery() external;
    function finalizeLiquidity(uint256 tokenId) external;
    function claimRefundETH(address receiver) external returns (uint256 amount);
    function claimRefundToken(uint8 leg, uint256 units, address receiver, uint256 minNet)
        external
        returns (uint256 debit, uint256 credit);
    function previewRefundToken(address user, uint8 leg, uint256 units)
        external
        view
        returns (bool queryable, uint256 availableUnits, uint256 remainingUnits, uint256 payout);
    function claimMETF(address receiver) external returns (uint256 amount);
    function claimRecoveryFee(address receiver) external returns (uint256 amount);

    function state() external view returns (State);
    function systemConfigured() external view returns (bool);
    function setupAuthority() external view returns (address);
    function opener() external view returns (address);
    function keeper() external view returns (address);
    function capacitySigner() external view returns (address);
    function founder() external view returns (address);
    function minExecutableTranche() external view returns (uint256);
    function minRaise() external view returns (uint256);
    function maxRaise() external view returns (uint256);
    function perWalletCap() external view returns (uint256);
    function windowStart() external view returns (uint64);
    function windowEnd() external view returns (uint64);
    function commitDeadline() external view returns (uint64);
    function launchDeadline() external view returns (uint64);
    function activeCap() external view returns (uint256);
    function activeFounderNotional() external view returns (uint256);
    function requiredFounderNotional() external view returns (uint256);
    function reservedFee() external view returns (uint256);
    function basketBudget() external view returns (uint256);
    function totalCommittedETH() external view returns (uint256);
    function totalExecutedETH() external view returns (uint256);
    function trackedEthBalance() external view returns (uint256);
    function userCommittedETH(address user) external view returns (uint256);
    function usedReceiptNonce(uint256 nonce) external view returns (bool);
    function routeHash() external view returns (bytes32);
    function expectedSeedConfigHash() external view returns (bytes32);
    function referenceRateX18(uint256 index) external view returns (uint256);
    function trancheNonce() external view returns (uint256);
    function pendingTrancheCommitment() external view returns (bytes32);
    function pendingTrancheBlock() external view returns (uint64);
    function firstSuccessfulTrancheAt() external view returns (uint64);
    function lastSuccessfulTrancheAt() external view returns (uint64);
    function v2StartTimestamp() external view returns (uint32);
    function v2EndTimestamp() external view returns (uint32);
    function observedEnd() external view returns (uint32);
    function refundRemainingUnits(uint256 asset) external view returns (uint256);
    function refundUnitsUsed(address user, uint256 asset) external view returns (uint256);
    function processedMETFCommitmentUnits() external view returns (uint256);
}

abstract contract GenesisTestBase is Test {
    uint256 internal constant CAPACITY_SIGNER_KEY = 0xA11CE;
    uint256 internal constant CHAIN_ID = 46_630;
    uint256 internal constant NOW = 1_800_000_000;
    uint256 internal constant MIN_EXECUTABLE = 0.01 ether;
    uint256 internal constant MAX_RAISE = 20 ether;
    uint256 internal constant FOUNDER_NOTIONAL = 2 ether;
    bytes32 internal constant ROUTES_HASH = keccak256("five-final-genesis-routes");
    bytes32 internal constant SEED_CONFIG_HASH = keccak256("immutable-seed-parameters");

    address internal setupAuthority = address(0x5100);
    address internal opener = address(0x0A11);
    address internal keeper = address(0xB0B0);
    address internal founder = address(0xF012);
    address internal alice = address(0xA11C);
    address internal bob = address(0xB0B);
    address internal carol = address(0xCA401);
    address internal capacitySigner;

    IGenesisEscrow internal genesis;
    GenesisTokenMock[5] internal assets;
    GenesisTokenMock internal weth;
    GenesisVaultMock internal vault;
    GenesisMetfMock internal metf;
    GenesisPositionManagerMock internal positionManager;
    GenesisSeedMock internal seed;
    GenesisLockMock internal lock;
    GenesisFeeCollectorMock internal collector;
    GenesisHookMock internal hook;
    GenesisZapMock internal zap;
    address[5] internal pools;

    uint256 internal nextReceiptNonce = 1;

    function setUp() public virtual {
        vm.chainId(CHAIN_ID);
        vm.warp(NOW);
        vm.roll(1_000_000);
        capacitySigner = vm.addr(CAPACITY_SIGNER_KEY);
        vm.deal(alice, 100 ether);
        vm.deal(bob, 100 ether);
        vm.deal(carol, 100 ether);
        vm.deal(founder, 100 ether);

        genesis = _deployGenesis(setupAuthority, opener, keeper, capacitySigner, founder, MIN_EXECUTABLE, MAX_RAISE);
        _deploySystem(GenesisZapMock.Venue.V3);
    }

    function _deployGenesis(
        address setup_,
        address opener_,
        address keeper_,
        address signer_,
        address founder_,
        uint256 minExecutable_,
        uint256 maxRaise_
    ) internal returns (IGenesisEscrow deployed) {
        bytes memory initCode = abi.encodePacked(
            type(GenesisEscrow).creationCode,
            abi.encode(setup_, opener_, keeper_, signer_, founder_, minExecutable_, maxRaise_)
        );
        address result;
        assembly ("memory-safe") {
            result := create(0, add(initCode, 0x20), mload(initCode))
        }
        assertNotEq(result, address(0), "new graph-independent Genesis constructor must deploy");
        deployed = IGenesisEscrow(result);
    }

    function _deploySystem(GenesisZapMock.Venue venue) internal {
        address[5] memory basket;
        for (uint256 i; i < 5; ++i) {
            assets[i] = new GenesisTokenMock(string.concat("Asset", vm.toString(i)), string.concat("A", vm.toString(i)));
            basket[i] = address(assets[i]);
        }
        weth = new GenesisTokenMock("Wrapped ETH", "WETH");
        vault = new GenesisVaultMock(basket);
        metf = new GenesisMetfMock(address(vault));
        positionManager = new GenesisPositionManagerMock();
        seed = new GenesisSeedMock(founder, address(positionManager));
        seed.setSeedConfigHash(SEED_CONFIG_HASH);
        seed.setRequiredFounderNotional(FOUNDER_NOTIONAL);
        lock = new GenesisLockMock(address(positionManager), address(seed));
        seed.setLock(address(lock));
        collector = new GenesisFeeCollectorMock();

        for (uint256 i; i < 5; ++i) {
            if (venue == GenesisZapMock.Venue.V2) {
                pools[i] = address(new GenesisV2PoolMock(address(weth), address(assets[i]), address(0xF200)));
            } else {
                pools[i] = address(new GenesisV3PoolMock(address(weth), address(assets[i]), address(0xF300)));
            }
        }
        zap = new GenesisZapMock(
            address(vault),
            address(metf),
            address(collector),
            address(weth),
            address(genesis),
            address(seed),
            pools,
            venue,
            ROUTES_HASH
        );
        hook = new GenesisHookMock(address(collector), address(metf));

        bytes32 commitment = _vaultSystemCommitment();
        vault.setSystemCommitment(commitment);
    }

    function _configureSystem() internal {
        IGenesisEscrow.SystemConfig memory config = _systemConfig();
        vm.prank(setupAuthority);
        genesis.configureSystem(config);

        seed.configure(address(vault), address(metf), address(zap), address(genesis));
        vault.setSystem(
            address(metf),
            address(genesis),
            address(lock),
            address(positionManager),
            address(seed),
            _vaultSystemCommitment()
        );
        zap.finalizeRoutes();
        collector.configure(address(zap), address(hook), address(genesis));
        vm.prank(founder);
        seed.fund{value: 10 ether}();
    }

    function _systemConfig() internal view returns (IGenesisEscrow.SystemConfig memory config) {
        config = IGenesisEscrow.SystemConfig({
            vault: address(vault),
            metf: address(metf),
            zap: address(zap),
            feeCollector: address(collector),
            hook: address(hook),
            liquiditySeedEscrow: address(seed),
            liquidityLock: address(lock),
            positionManager: address(positionManager),
            vaultCodehash: address(vault).codehash,
            metfCodehash: address(metf).codehash,
            zapCodehash: address(zap).codehash,
            feeCollectorCodehash: address(collector).codehash,
            hookCodehash: address(hook).codehash,
            liquiditySeedEscrowCodehash: address(seed).codehash,
            liquidityLockCodehash: address(lock).codehash,
            positionManagerCodehash: address(positionManager).codehash,
            routesHash: ROUTES_HASH,
            seedConfigHash: SEED_CONFIG_HASH
        });
    }

    function _configureAndOpen() internal {
        _configureSystem();
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(MAX_RAISE, FOUNDER_NOTIONAL);
        vm.prank(opener);
        genesis.open(receipt, _sign(receipt));
    }

    function _depositMinimum() internal {
        uint256 minimum = genesis.minRaise();
        uint256 half = minimum / 2;
        half -= half % 500;
        vm.prank(alice);
        genesis.deposit{value: half}();
        vm.prank(bob);
        genesis.deposit{value: minimum - half}();
    }

    function _commitGenesis() internal {
        vm.warp(genesis.windowEnd());
        CapacityReceipt.CapacityReceiptData memory receipt = _receipt(genesis.activeCap(), FOUNDER_NOTIONAL);
        genesis.commit(receipt, _sign(receipt));
    }

    function _executeAllTranches() internal {
        uint256 budget = genesis.basketBudget();
        uint256 maxTranche = (budget / 10) - ((budget / 10) % 5);
        while (genesis.state() != IGenesisEscrow.State.LiquidityPending) {
            uint256 remaining = budget - genesis.totalExecutedETH();
            uint256 amount = remaining < maxTranche ? remaining : maxTranche;
            uint256[5] memory minOut = _minimumOut(amount);
            bytes32 salt = keccak256(abi.encode("tranche", genesis.trancheNonce()));
            bytes32 commitment = _trancheCommitment(amount, minOut, salt);
            vm.prank(keeper);
            genesis.commitTranche(commitment);
            vm.roll(genesis.pendingTrancheBlock() + 50);

            uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
            if (genesis.firstSuccessfulTrancheAt() != 0 && amount == remaining) {
                earliest = Math.max(earliest, genesis.firstSuccessfulTrancheAt() + 2 hours);
            }
            if (vm.getBlockTimestamp() < earliest) vm.warp(earliest);
            vm.prank(keeper);
            genesis.executeTranche(amount, minOut, salt);
        }
    }

    function _minimumOut(uint256 amount) internal view returns (uint256[5] memory minOut) {
        uint256 leg = amount / 5;
        for (uint256 i; i < 5; ++i) {
            minOut[i] = Math.mulDiv(leg, genesis.referenceRateX18(i) * 97, 1e20);
        }
    }

    function _trancheCommitment(uint256 amount, uint256[5] memory minOut, bytes32 salt)
        internal
        view
        returns (bytes32)
    {
        return keccak256(
            abi.encode(
                block.chainid,
                address(genesis),
                genesis.routeHash(),
                genesis.trancheNonce(),
                genesis.totalExecutedETH(),
                amount,
                minOut,
                salt
            )
        );
    }

    function _finalize() internal {
        uint256 tokenId = 77;
        lock.setLockedTokenId(tokenId);
        positionManager.setOwner(tokenId, address(lock));
        seed.callFinalize(tokenId);
    }

    function _receipt(uint256 cap, uint256 founderNotional)
        internal
        returns (CapacityReceipt.CapacityReceiptData memory data)
    {
        uint256 snapshotBlock = vm.getBlockNumber();
        uint256 snapshotTimestamp = vm.getBlockTimestamp();
        data = CapacityReceipt.CapacityReceiptData({
            chainId: block.chainid,
            genesis: address(genesis),
            routesHash: ROUTES_HASH,
            seedConfigHash: SEED_CONFIG_HASH,
            snapshotBlock: snapshotBlock,
            snapshotTimestamp: snapshotTimestamp,
            cap: cap,
            founderNotional: founderNotional,
            expiresAt: snapshotTimestamp + 1 hours,
            nonce: nextReceiptNonce++
        });
    }

    function _sign(CapacityReceipt.CapacityReceiptData memory data) internal view returns (bytes memory signature) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(CAPACITY_SIGNER_KEY, CapacityReceipt.digest(data));
        signature = abi.encodePacked(r, s, v);
    }

    function _vaultSystemCommitment() internal view returns (bytes32) {
        bytes32 typehash = keccak256(
            "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
        );
        return keccak256(
            abi.encode(
                typehash,
                block.chainid,
                address(vault),
                address(metf),
                address(metf).codehash,
                address(genesis),
                address(genesis).codehash,
                address(lock),
                address(lock).codehash,
                address(positionManager),
                address(positionManager).codehash,
                address(seed),
                address(seed).codehash
            )
        );
    }
}
