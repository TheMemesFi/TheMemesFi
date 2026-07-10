// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

import {RehearseGenesis} from "../script/RehearseGenesis.s.sol";
import {SystemDeploymentFactory} from "../src/deployment/SystemDeploymentFactory.sol";
import {BasketVault} from "../src/BasketVault.sol";
import {CapacityReceipt} from "../src/libraries/CapacityReceipt.sol";
import {FeeCollector} from "../src/FeeCollector.sol";
import {GenesisEscrow} from "../src/GenesisEscrow.sol";
import {LiquidityLock} from "../src/LiquidityLock.sol";
import {LiquiditySeedEscrow} from "../src/LiquiditySeedEscrow.sol";
import {METF} from "../src/METF.sol";
import {ZapRouter} from "../src/ZapRouter.sol";

/// @notice No-RPC, no-keystore, no-broadcast proof of the two honest Task-18 lanes.
/// @dev Lane A uses the pinned production manifest and proves that a 0.006 ETH
///      Genesis cannot pass the production 1 ETH floor. Lane B uses a generated,
///      source-checked NON-PRODUCTION harness whose sole semantic change removes
///      that floor, then executes the complete lifecycle with six wei of seed.
contract SimulateTestnetDualLane is RehearseGenesis {
    uint256 private constant TESTNET_CHAIN_ID = 46_630;
    uint256 private constant CAPACITY_SIGNER_KEY = 0xA11CE;
    uint256 private constant PARTICIPANT_A_KEY = 0xA11C;
    uint256 private constant PARTICIPANT_B_KEY = 0xB0B;
    uint256 private constant ZAP_USER_KEY = 0xCA401;

    uint256 private constant TARGET_GENESIS = 0.006 ether;
    uint256 private constant TARGET_MIN_EXECUTABLE = 0.000594 ether;
    uint256 private constant TARGET_FEE = 0.00006 ether;
    uint256 private constant TARGET_BASKET_BUDGET = 0.00594 ether;
    uint256 private constant TARGET_TRANCHE = 0.000594 ether;
    uint256 private constant MAX_RAISE = 2 ether;
    uint256 private constant FOUNDER_BASKET_SEED = 5 wei;
    uint256 private constant FOUNDER_LP_SEED = 1 wei;
    uint256 private constant FOUNDER_TOTAL_SEED = 6 wei;
    uint256 private constant PARTICIPANT_DEPOSIT = 0.003 ether;
    uint256 private constant WITHDRAWAL_AND_TOP_UP = 0.0006 ether;
    uint256 private constant ZAP_BUY_GROSS = 500 wei;

    uint256 private constant GENESIS_TOTAL_SUPPLY = 1_000_000_000e18;
    uint256 private constant LOCKED_BOOTSTRAP_SHARES = 1_000_000;
    uint256 private constant ACTION_CAPACITY = 40;

    struct ActionRecord {
        string name;
        address target;
        uint256 value;
        bytes32 calldataHash;
        uint256 gasUsed;
    }

    struct ActionLog {
        ActionRecord[] records;
        uint256 count;
    }

    struct DeploymentSnapshot {
        address deploymentFactory;
        bytes32 graphHash;
        address[3] libraries;
        bytes32[3] libraryCodehashes;
        address[8] contracts_;
        bytes32[8] contractCodehashes;
        bool setupErased;
        bytes32 coreReceiptSha256;
    }

    struct LaneAResult {
        DeploymentSnapshot deployment;
        uint256 graphGasUsed;
        uint256 minExecutableTranche;
        uint256 minRaise;
        bool lowRaiseOpenRejected;
        bytes32 lowRaiseRevertHash;
        ActionLog actions;
    }

    struct LaneBResult {
        DeploymentSnapshot deployment;
        uint256 graphGasUsed;
        uint256 minExecutableTranche;
        uint256 minRaise;
        uint256 reservedFee;
        uint256 basketBudget;
        uint256 trancheCount;
        uint256 trancheAmount;
        uint256 trancheTotal;
        uint256 seedNotional;
        uint256 seedBasketEth;
        uint256 seedLpBudget;
        uint256 tokenId;
        uint256 liquidity;
        uint256 lpNative;
        uint256 lpMetf;
        uint256 lockedMetf;
        uint256 claimedA;
        uint256 claimedB;
        uint256 zapBuyShares;
        uint256 zapSellEth;
        uint256 directRedeemShares;
        uint256[5] inKindPaid;
        uint256 genesisFee;
        uint256 zapBuyFee;
        uint256 zapSellFee;
        uint256 collectorFees;
        bool nftPermanentlyLocked;
        bool finalAccountingExact;
        ActionLog actions;
    }

    error SimulationInvariant(bytes32 name);

    /// @dev Lane A runs in its own fresh Forge EVM to keep the evidence encoder bounded.
    function dryRunLaneAAndWrite(string calldata receiptPath) external {
        _prepareLocalEvm();
        BytecodeIdentity memory productionIdentity = _pinAndVerifyBytecodeManifest();
        bytes32 productionSourceSha256 = sha256(bytes(vm.readFile("src/GenesisEscrow.sol")));
        bytes32 harnessSourceSha256 = sha256(bytes(vm.readFile("script/task18/GenesisEscrowLowRaiseHarness.sol")));
        bytes32 generatorSha256 = sha256(bytes(vm.readFile("script/task18/generate_low_raise_harness.py")));
        LaneAResult memory laneA = _runProductionLane(string.concat(receiptPath, ".core.json"));

        string memory receiptKey = "task18-dual-lane-a-receipt";
        _serializeBase(receiptKey);
        _serializeSource(
            receiptKey, productionIdentity, productionSourceSha256, harnessSourceSha256, generatorSha256, bytes32(0)
        );
        string memory receiptJson = _serializeLaneA(receiptKey, laneA);
        vm.writeJson(receiptJson, receiptPath);
    }

    /// @dev Lane B is a second fresh Forge EVM and remains explicitly non-production.
    function dryRunLaneBAndWrite(string calldata receiptPath, string calldata harnessManifestPath) external {
        _prepareLocalEvm();
        BytecodeIdentity memory productionIdentity = _pinAndVerifyBytecodeManifest();
        bytes32 productionSourceSha256 = sha256(bytes(vm.readFile("src/GenesisEscrow.sol")));
        bytes32 harnessSourceSha256 = sha256(bytes(vm.readFile("script/task18/GenesisEscrowLowRaiseHarness.sol")));
        bytes32 generatorSha256 = sha256(bytes(vm.readFile("script/task18/generate_low_raise_harness.py")));
        bytes32 harnessManifestSha256 = sha256(bytes(vm.readFile(harnessManifestPath)));

        vm.setEnv("TASK10_BYTECODE_MANIFEST", harnessManifestPath);
        LaneBResult memory laneB = _runHarnessLane(string.concat(receiptPath, ".core.json"));

        string memory receiptKey = "task18-dual-lane-b-receipt";
        _serializeBase(receiptKey);
        _serializeSource(
            receiptKey,
            productionIdentity,
            productionSourceSha256,
            harnessSourceSha256,
            generatorSha256,
            harnessManifestSha256
        );
        string memory receiptJson = _serializeLaneB(receiptKey, laneB);
        vm.writeJson(receiptJson, receiptPath);
    }

    function _prepareLocalEvm() internal {
        vm.chainId(TESTNET_CHAIN_ID);
        vm.warp(1_800_000_000);
        vm.roll(1_000_000);
    }

    function _runProductionLane(string memory coreReceiptPath) internal returns (LaneAResult memory lane) {
        lane.actions.records = new ActionRecord[](ACTION_CAPACITY);
        DeploymentConfig memory config = _smallConfig();
        uint256 gasBefore = gasleft();
        Result memory deployed = _deployExactProductionGraph(config);
        lane.graphGasUsed = gasBefore - gasleft();
        lane.deployment = _snapshotDeployment(deployed);
        _writeRuntimeFiles(deployed, coreReceiptPath);
        vm.writeJson(_coreReceiptJson(config, deployed, coreReceiptPath), coreReceiptPath);
        lane.deployment.coreReceiptSha256 = sha256(bytes(vm.readFile(coreReceiptPath)));
        _record(
            lane.actions,
            "deploy-and-close-production-graph",
            deployed.deploymentFactory,
            0,
            abi.encode(config),
            lane.graphGasUsed
        );

        GenesisEscrow genesis = GenesisEscrow(payable(deployed.contracts_.genesisEscrow));
        LiquiditySeedEscrow seed = LiquiditySeedEscrow(payable(deployed.contracts_.liquiditySeedEscrow));
        lane.minExecutableTranche = genesis.minExecutableTranche();
        lane.minRaise = genesis.minRaise();
        _require(lane.minExecutableTranche == TARGET_MIN_EXECUTABLE, "production-min-exec");
        _require(lane.minRaise == 1 ether, "production-min-raise");

        vm.deal(config.roles.founder, FOUNDER_TOTAL_SEED);
        bytes memory fundData = abi.encodeCall(LiquiditySeedEscrow.fund, ());
        gasBefore = gasleft();
        vm.prank(config.roles.founder);
        seed.fund{value: FOUNDER_TOTAL_SEED}();
        _record(lane.actions, "fund-six-wei-seed", address(seed), FOUNDER_TOTAL_SEED, fundData, gasBefore - gasleft());

        CapacityReceipt.CapacityReceiptData memory receipt = _smallReceipt(genesis, deployed, 1);
        bytes memory openData = abi.encodeCall(GenesisEscrow.open, (receipt, _signReceipt(receipt)));
        gasBefore = gasleft();
        vm.prank(config.roles.opener);
        (bool opened, bytes memory revertData) = address(genesis).call(openData);
        uint256 openGas = gasBefore - gasleft();
        lane.lowRaiseOpenRejected = !opened && genesis.state() == GenesisEscrow.State.Configured;
        lane.lowRaiseRevertHash = keccak256(revertData);
        _record(lane.actions, "open-0.006-production-rejected", address(genesis), 0, openData, openGas);
        _require(lane.lowRaiseOpenRejected && revertData.length >= 4, "production-open-revert");
    }

    function _runHarnessLane(string memory coreReceiptPath) internal returns (LaneBResult memory lane) {
        lane.actions.records = new ActionRecord[](ACTION_CAPACITY);
        DeploymentConfig memory config = _smallConfig();
        uint256 gasBefore = gasleft();
        Result memory deployed = _deployExactProductionGraph(config);
        lane.graphGasUsed = gasBefore - gasleft();
        lane.deployment = _snapshotDeployment(deployed);
        _writeRuntimeFiles(deployed, coreReceiptPath);
        vm.writeJson(_coreReceiptJson(config, deployed, coreReceiptPath), coreReceiptPath);
        lane.deployment.coreReceiptSha256 = sha256(bytes(vm.readFile(coreReceiptPath)));
        _record(
            lane.actions,
            "deploy-and-close-non-production-harness-graph",
            deployed.deploymentFactory,
            0,
            abi.encode(config),
            lane.graphGasUsed
        );

        GenesisEscrow genesis = GenesisEscrow(payable(deployed.contracts_.genesisEscrow));
        LiquiditySeedEscrow seed = LiquiditySeedEscrow(payable(deployed.contracts_.liquiditySeedEscrow));
        lane.minExecutableTranche = genesis.minExecutableTranche();
        lane.minRaise = genesis.minRaise();
        lane.seedNotional = seed.requiredFounderNotional();
        lane.seedBasketEth = seed.basketEth();
        lane.seedLpBudget = seed.lpNativeBudget();
        _require(lane.minExecutableTranche == TARGET_MIN_EXECUTABLE, "harness-min-exec");
        _require(lane.minRaise == TARGET_GENESIS, "harness-derived-min-raise");
        _require(lane.seedNotional == FOUNDER_TOTAL_SEED, "six-wei-seed");

        _fundAndOpen(config, deployed, genesis, seed, lane.actions);
        _depositAndCommit(config, deployed, genesis, lane.actions);
        _executeTenTranches(config, deployed, genesis, lane);

        METF metf = METF(deployed.contracts_.metf);
        _require(metf.totalSupply() == GENESIS_TOTAL_SUPPLY, "genesis-supply");
        _require(metf.balanceOf(deployed.contracts_.liquidityLock) == LOCKED_BOOTSTRAP_SHARES, "bootstrap-lock");

        bytes memory seedData = abi.encodeCall(LiquiditySeedEscrow.seedAndLockAndFinalize, ());
        gasBefore = gasleft();
        lane.tokenId = seed.seedAndLockAndFinalize();
        _record(lane.actions, "seed-six-wei-lock-and-finalize", address(seed), 0, seedData, gasBefore - gasleft());
        lane.liquidity = seed.liquidity();
        lane.lpNative = seed.lpNative();
        lane.lpMetf = seed.lpMetf();
        lane.lockedMetf = metf.balanceOf(deployed.contracts_.liquidityLock);
        lane.nftPermanentlyLocked = _liquidityIsCanonicalAndLocked(config, deployed, lane.tokenId);
        _require(genesis.state() == GenesisEscrow.State.Finalized, "finalized");

        _exerciseClaimsZapAndRedeem(config, deployed, genesis, lane);
        _finalAccounting(config, deployed, genesis, seed, lane);
    }

    function _smallConfig() internal returns (DeploymentConfig memory config) {
        config = _controlledTestnetConfig();
        config.policy.minExecutableTranche = TARGET_MIN_EXECUTABLE;
        config.policy.maxRaise = MAX_RAISE;
        config.policy.basketEth = FOUNDER_BASKET_SEED;
        config.policy.lpNativeBudget = FOUNDER_LP_SEED;
    }

    function _fundAndOpen(
        DeploymentConfig memory config,
        Result memory deployed,
        GenesisEscrow genesis,
        LiquiditySeedEscrow seed,
        ActionLog memory actions
    ) internal {
        vm.deal(config.roles.founder, FOUNDER_TOTAL_SEED);
        uint256 gasBefore = gasleft();
        vm.prank(config.roles.founder);
        seed.fund{value: FOUNDER_TOTAL_SEED}();
        _record(
            actions,
            "fund-six-wei-seed",
            address(seed),
            FOUNDER_TOTAL_SEED,
            abi.encodeCall(LiquiditySeedEscrow.fund, ()),
            gasBefore - gasleft()
        );

        CapacityReceipt.CapacityReceiptData memory receipt = _smallReceipt(genesis, deployed, 1);
        bytes memory data = abi.encodeCall(GenesisEscrow.open, (receipt, _signReceipt(receipt)));
        gasBefore = gasleft();
        vm.prank(config.roles.opener);
        genesis.open(receipt, _signReceipt(receipt));
        _record(actions, "open-0.006-harness-genesis", address(genesis), 0, data, gasBefore - gasleft());
        _require(genesis.state() == GenesisEscrow.State.Open, "harness-open");
    }

    function _depositAndCommit(
        DeploymentConfig memory config,
        Result memory deployed,
        GenesisEscrow genesis,
        ActionLog memory actions
    ) internal {
        address participantA = vm.addr(PARTICIPANT_A_KEY);
        address participantB = vm.addr(PARTICIPANT_B_KEY);
        vm.deal(participantA, PARTICIPANT_DEPOSIT);
        vm.deal(participantB, PARTICIPANT_DEPOSIT);

        uint256 gasBefore = gasleft();
        vm.prank(participantA);
        genesis.deposit{value: PARTICIPANT_DEPOSIT}();
        _record(
            actions,
            "participant-a-deposit",
            address(genesis),
            PARTICIPANT_DEPOSIT,
            abi.encodeCall(GenesisEscrow.deposit, ()),
            gasBefore - gasleft()
        );
        gasBefore = gasleft();
        vm.prank(participantB);
        genesis.deposit{value: PARTICIPANT_DEPOSIT}();
        _record(
            actions,
            "participant-b-deposit",
            address(genesis),
            PARTICIPANT_DEPOSIT,
            abi.encodeCall(GenesisEscrow.deposit, ()),
            gasBefore - gasleft()
        );

        gasBefore = gasleft();
        vm.prank(participantA);
        genesis.withdraw(WITHDRAWAL_AND_TOP_UP);
        _record(
            actions,
            "participant-a-withdraw",
            address(genesis),
            0,
            abi.encodeCall(GenesisEscrow.withdraw, (WITHDRAWAL_AND_TOP_UP)),
            gasBefore - gasleft()
        );
        gasBefore = gasleft();
        vm.prank(participantA);
        genesis.deposit{value: WITHDRAWAL_AND_TOP_UP}();
        _record(
            actions,
            "participant-a-top-up",
            address(genesis),
            WITHDRAWAL_AND_TOP_UP,
            abi.encodeCall(GenesisEscrow.deposit, ()),
            gasBefore - gasleft()
        );
        _require(genesis.totalCommittedETH() == TARGET_GENESIS, "genesis-committed");

        uint256 end = genesis.windowEnd();
        vm.warp(end - 3_600);
        gasBefore = gasleft();
        genesis.checkpointV2Start();
        _record(
            actions,
            "checkpoint-v2-start",
            address(genesis),
            0,
            abi.encodeCall(GenesisEscrow.checkpointV2Start, ()),
            gasBefore - gasleft()
        );
        vm.warp(end);
        gasBefore = gasleft();
        genesis.checkpointV2End();
        _record(
            actions,
            "checkpoint-v2-end",
            address(genesis),
            0,
            abi.encodeCall(GenesisEscrow.checkpointV2End, ()),
            gasBefore - gasleft()
        );

        CapacityReceipt.CapacityReceiptData memory closing = _smallReceipt(genesis, deployed, 2);
        bytes memory commitData = abi.encodeCall(GenesisEscrow.commit, (closing, _signReceipt(closing)));
        gasBefore = gasleft();
        genesis.commit(closing, _signReceipt(closing));
        _record(actions, "commit-genesis", address(genesis), 0, commitData, gasBefore - gasleft());
        _require(genesis.state() == GenesisEscrow.State.Committed, "genesis-commit");
        _require(genesis.reservedFee() == TARGET_FEE, "genesis-fee");
        _require(genesis.basketBudget() == TARGET_BASKET_BUDGET, "genesis-budget");
    }

    function _executeTenTranches(
        DeploymentConfig memory config,
        Result memory deployed,
        GenesisEscrow genesis,
        LaneBResult memory lane
    ) internal {
        uint256 budget = genesis.basketBudget();
        uint256 tranche = budget / 10;
        _require(tranche == TARGET_TRANCHE && tranche != 0 && tranche % 5 == 0, "equal-tranche");
        lane.trancheAmount = tranche;

        for (uint256 i; i < 10; ++i) {
            uint256[5] memory minOut = _trancheMinimums(genesis, tranche);
            bytes32 salt = keccak256(abi.encode("task18-low-raise-tranche", i));
            bytes32 commitment = keccak256(
                abi.encode(
                    block.chainid,
                    deployed.contracts_.genesisEscrow,
                    deployed.routeHash,
                    genesis.trancheNonce(),
                    genesis.totalExecutedETH(),
                    tranche,
                    minOut,
                    salt
                )
            );
            bytes memory commitData = abi.encodeCall(GenesisEscrow.commitTranche, (commitment));
            uint256 gasBefore = gasleft();
            vm.prank(config.roles.keeper);
            genesis.commitTranche(commitment);
            _record(
                lane.actions,
                string.concat("commit-tranche-", vm.toString(i + 1)),
                address(genesis),
                0,
                commitData,
                gasBefore - gasleft()
            );

            vm.roll(genesis.pendingTrancheBlock() + 50);
            uint256 earliest = genesis.lastSuccessfulTrancheAt() + 12 minutes;
            if (i == 9) earliest = Math.max(earliest, genesis.firstSuccessfulTrancheAt() + 2 hours);
            if (block.timestamp < earliest) vm.warp(earliest);
            bytes memory executeData = abi.encodeCall(GenesisEscrow.executeTranche, (tranche, minOut, salt));
            gasBefore = gasleft();
            vm.prank(config.roles.keeper);
            genesis.executeTranche(tranche, minOut, salt);
            _record(
                lane.actions,
                string.concat("execute-tranche-", vm.toString(i + 1)),
                address(genesis),
                0,
                executeData,
                gasBefore - gasleft()
            );
        }

        lane.trancheCount = genesis.trancheNonce();
        lane.trancheTotal = genesis.totalExecutedETH();
        lane.reservedFee = genesis.reservedFee();
        lane.basketBudget = genesis.basketBudget();
        _require(lane.trancheCount == 10 && lane.trancheTotal == budget, "tranche-complete");
        _require(genesis.state() == GenesisEscrow.State.LiquidityPending, "liquidity-pending");
    }

    function _exerciseClaimsZapAndRedeem(
        DeploymentConfig memory config,
        Result memory deployed,
        GenesisEscrow genesis,
        LaneBResult memory lane
    ) internal {
        METF metf = METF(deployed.contracts_.metf);
        BasketVault vault = BasketVault(deployed.contracts_.basketVault);
        FeeCollector collector = FeeCollector(payable(deployed.contracts_.feeCollector));
        ZapRouter zap = ZapRouter(payable(deployed.contracts_.zapRouter));
        address participantA = vm.addr(PARTICIPANT_A_KEY);
        address participantB = vm.addr(PARTICIPANT_B_KEY);
        address zapUser = vm.addr(ZAP_USER_KEY);

        uint256 gasBefore = gasleft();
        vm.prank(participantA);
        lane.claimedA = genesis.claimMETF(participantA);
        _record(
            lane.actions,
            "claim-metf-a",
            address(genesis),
            0,
            abi.encodeCall(GenesisEscrow.claimMETF, (participantA)),
            gasBefore - gasleft()
        );
        gasBefore = gasleft();
        vm.prank(participantB);
        lane.claimedB = genesis.claimMETF(participantB);
        _record(
            lane.actions,
            "claim-metf-b",
            address(genesis),
            0,
            abi.encodeCall(GenesisEscrow.claimMETF, (participantB)),
            gasBefore - gasleft()
        );
        _require(lane.claimedA != 0 && lane.claimedB != 0, "genesis-claims");

        vm.deal(zapUser, ZAP_BUY_GROSS);
        uint256[5] memory splits;
        uint256[5] memory minOut;
        uint256 net = ZAP_BUY_GROSS - ZAP_BUY_GROSS / 100;
        for (uint256 i; i < 5; ++i) {
            splits[i] = net / 5;
            minOut[i] = splits[i] * 97 / 100;
        }
        uint256 feeBefore = collector.totalProjectFeesReceived();
        bytes memory zapInData = abi.encodeCall(ZapRouter.zapIn, (splits, minOut, 1, zapUser));
        gasBefore = gasleft();
        vm.prank(zapUser);
        lane.zapBuyShares = zap.zapIn{value: ZAP_BUY_GROSS}(splits, minOut, 1, zapUser);
        _record(lane.actions, "zap-buy", address(zap), ZAP_BUY_GROSS, zapInData, gasBefore - gasleft());
        lane.zapBuyFee = collector.totalProjectFeesReceived() - feeBefore;
        _require(lane.zapBuyShares != 0 && lane.zapBuyFee == ZAP_BUY_GROSS / 100, "zap-buy");

        uint256[5] memory saleLegs = vault.previewRedeem(lane.zapBuyShares);
        uint256 grossSale;
        for (uint256 i; i < 5; ++i) {
            grossSale += saleLegs[i];
        }
        gasBefore = gasleft();
        vm.prank(zapUser);
        metf.approve(address(zap), lane.zapBuyShares);
        _record(
            lane.actions,
            "approve-zap-sell",
            address(metf),
            0,
            abi.encodeCall(IERC20.approve, (address(zap), lane.zapBuyShares)),
            gasBefore - gasleft()
        );
        uint256[5] memory zeroMinimums;
        feeBefore = collector.totalProjectFeesReceived();
        bytes memory zapOutData = abi.encodeCall(ZapRouter.zapOut, (lane.zapBuyShares, zeroMinimums, 1, zapUser));
        gasBefore = gasleft();
        vm.prank(zapUser);
        lane.zapSellEth = zap.zapOut(lane.zapBuyShares, zeroMinimums, 1, zapUser);
        _record(lane.actions, "zap-sell", address(zap), 0, zapOutData, gasBefore - gasleft());
        lane.zapSellFee = collector.totalProjectFeesReceived() - feeBefore;
        _require(lane.zapSellEth == grossSale - lane.zapSellFee, "zap-sell");

        lane.directRedeemShares = lane.claimedA / 1_000;
        bytes memory redeemData =
            abi.encodeCall(BasketVault.redeem, (lane.directRedeemShares, zeroMinimums, participantA, participantA));
        uint256[5] memory deferred;
        gasBefore = gasleft();
        vm.prank(participantA);
        (lane.inKindPaid, deferred) = vault.redeem(lane.directRedeemShares, zeroMinimums, participantA, participantA);
        _record(lane.actions, "in-kind-redeem", address(vault), 0, redeemData, gasBefore - gasleft());
        for (uint256 i; i < 5; ++i) {
            _require(lane.inKindPaid[i] != 0 && deferred[i] == 0, "in-kind-leg");
        }

        lane.genesisFee = genesis.reservedFee();
        lane.collectorFees = collector.totalProjectFeesReceived();
        _require(lane.collectorFees == lane.genesisFee + lane.zapBuyFee + lane.zapSellFee, "fee-accounting");
    }

    function _finalAccounting(
        DeploymentConfig memory config,
        Result memory deployed,
        GenesisEscrow genesis,
        LiquiditySeedEscrow seed,
        LaneBResult memory lane
    ) internal view {
        BasketVault vault = BasketVault(deployed.contracts_.basketVault);
        bool exact = address(genesis).balance == genesis.trackedEthBalance()
            && address(seed).balance == seed.prefundedETH() && deployed.contracts_.zapRouter.balance == 0
            && IERC20(config.infrastructure.weth).balanceOf(deployed.contracts_.zapRouter) == 0;
        for (uint256 i; i < 5; ++i) {
            exact = exact
                && vault.accountedBalance(config.basket[i]) == IERC20(config.basket[i]).balanceOf(address(vault))
                && vault.totalDeferredUnits(config.basket[i]) == 0
                && IERC20(config.basket[i]).balanceOf(deployed.contracts_.zapRouter) == 0
                && IERC20(config.basket[i]).balanceOf(deployed.contracts_.genesisEscrow) == 0
                && IERC20(config.basket[i]).balanceOf(deployed.contracts_.liquiditySeedEscrow) == 0;
        }
        lane.finalAccountingExact = exact;
    }

    function _smallReceipt(GenesisEscrow genesis, Result memory deployed, uint256 nonce)
        internal
        view
        returns (CapacityReceipt.CapacityReceiptData memory receipt)
    {
        receipt = CapacityReceipt.CapacityReceiptData({
            chainId: block.chainid,
            genesis: address(genesis),
            routesHash: deployed.routeHash,
            seedConfigHash: deployed.seedConfigHash,
            snapshotBlock: block.number,
            snapshotTimestamp: block.timestamp,
            cap: TARGET_GENESIS,
            founderNotional: FOUNDER_TOTAL_SEED,
            expiresAt: block.timestamp + 1 hours,
            nonce: nonce
        });
    }

    function _signReceipt(CapacityReceipt.CapacityReceiptData memory receipt)
        internal
        pure
        returns (bytes memory signature)
    {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(CAPACITY_SIGNER_KEY, CapacityReceipt.digest(receipt));
        signature = abi.encodePacked(r, s, v);
    }

    function _snapshotDeployment(Result memory deployed) internal view returns (DeploymentSnapshot memory snapshot) {
        snapshot.deploymentFactory = deployed.deploymentFactory;
        snapshot.graphHash = deployed.graphHash;
        snapshot.libraries = [
            deployed.libraries.genesisSystemValidation,
            deployed.libraries.genesisVerification,
            deployed.libraries.liquiditySeedValidation
        ];
        snapshot.contracts_ = [
            deployed.contracts_.metf,
            deployed.contracts_.basketVault,
            deployed.contracts_.zapRouter,
            deployed.contracts_.feeCollector,
            deployed.contracts_.feeHook,
            deployed.contracts_.genesisEscrow,
            deployed.contracts_.liquiditySeedEscrow,
            deployed.contracts_.liquidityLock
        ];
        for (uint256 i; i < 3; ++i) {
            snapshot.libraryCodehashes[i] = snapshot.libraries[i].codehash;
        }
        for (uint256 i; i < 8; ++i) {
            snapshot.contractCodehashes[i] = snapshot.contracts_[i].codehash;
        }
        snapshot.setupErased = _setupIsErased(deployed);
        _require(_verifiedProductionContractCount(deployed) == 8, "eight-contract-nodes");
        _require(SystemDeploymentFactory(deployed.deploymentFactory).deploymentSealed(), "graph-sealed");
    }

    function _record(
        ActionLog memory log,
        string memory name,
        address target,
        uint256 value,
        bytes memory callData,
        uint256 gasUsed
    ) internal pure {
        if (log.count >= log.records.length) revert SimulationInvariant("action-capacity");
        log.records[log.count++] = ActionRecord({
            name: name, target: target, value: value, calldataHash: keccak256(callData), gasUsed: gasUsed
        });
    }

    function _serializeBase(string memory key) internal {
        vm.serializeString(key, "receiptType", "metf.task18.dual-lane-local-simulation");
        vm.serializeUint(key, "schemaVersion", 1);
        vm.serializeUint(key, "chainId", TESTNET_CHAIN_ID);
        vm.serializeString(key, "status", "PASS_WITH_PRODUCTION_LIFECYCLE_BLOCKED_BY_1_ETH_FLOOR");
        vm.serializeBool(key, "broadcast", false);
        vm.serializeBool(key, "rpcUsed", false);
        vm.serializeBool(key, "keystoreUsed", false);
        vm.serializeBool(key, "syntheticFixtureSigners", true);
        vm.serializeString(key, "gasMeasurementKind", "in-call-gasleft-delta-not-transaction-gas");
    }

    function _serializeSource(
        string memory key,
        BytecodeIdentity memory identity,
        bytes32 productionSourceSha256,
        bytes32 harnessSourceSha256,
        bytes32 generatorSha256,
        bytes32 harnessManifestSha256
    ) internal {
        vm.serializeBytes32(key, "productionManifestSha256", identity.manifestSha256);
        vm.serializeString(key, "productionCompilerIdentity", identity.compilerIdentity);
        vm.serializeString(key, "productionCompilerInputSha256", identity.compilerInputSha256);
        vm.serializeString(key, "productionCompilerOutputSha256", identity.compilerOutputSha256);
        vm.serializeBytes32(key, "productionGenesisSourceSha256", productionSourceSha256);
        vm.serializeString(key, "harnessAdmission", "NON_PRODUCTION_LOCAL_SIMULATION_ONLY");
        vm.serializeUint(key, "harnessSemanticChangeCount", 1);
        vm.serializeString(key, "harnessSemanticChange", "remove production 1 ETH minRaise floor");
        vm.serializeBytes32(key, "harnessGeneratedSourceSha256", harnessSourceSha256);
        vm.serializeBytes32(key, "harnessGeneratorSha256", generatorSha256);
        vm.serializeBytes32(key, "harnessManifestSha256", harnessManifestSha256);
        vm.serializeString(key, "harnessCompiler", "solc-0.8.26 optimizer-200 evm-cancun viaIR-false");
    }

    function _serializeDeployment(string memory key, string memory prefix, DeploymentSnapshot memory deployment)
        internal
    {
        vm.serializeAddress(key, string.concat(prefix, "DeploymentFactory"), deployment.deploymentFactory);
        vm.serializeBytes32(key, string.concat(prefix, "GraphHash"), deployment.graphHash);
        vm.serializeBytes32(key, string.concat(prefix, "CoreReceiptSha256"), deployment.coreReceiptSha256);
        vm.serializeBool(key, string.concat(prefix, "SetupErased"), deployment.setupErased);
        vm.serializeUint(key, string.concat(prefix, "ContractCount"), 8);
        vm.serializeUint(key, string.concat(prefix, "LibraryCount"), 3);

        string[3] memory libraryNames = ["GenesisSystemValidation", "GenesisVerification", "LiquiditySeedValidation"];
        for (uint256 i; i < 3; ++i) {
            vm.serializeAddress(key, string.concat(prefix, libraryNames[i], "Address"), deployment.libraries[i]);
            vm.serializeBytes32(
                key, string.concat(prefix, libraryNames[i], "Codehash"), deployment.libraryCodehashes[i]
            );
        }
        string[8] memory contractNames = [
            "Metf",
            "BasketVault",
            "ZapRouter",
            "FeeCollector",
            "FeeHook",
            "GenesisEscrow",
            "LiquiditySeedEscrow",
            "LiquidityLock"
        ];
        for (uint256 i; i < 8; ++i) {
            vm.serializeAddress(key, string.concat(prefix, contractNames[i], "Address"), deployment.contracts_[i]);
            vm.serializeBytes32(
                key, string.concat(prefix, contractNames[i], "Codehash"), deployment.contractCodehashes[i]
            );
        }
    }

    function _serializeActions(string memory key, string memory prefix, ActionLog memory log) internal {
        vm.serializeUint(key, string.concat(prefix, "ActionCount"), log.count);
        uint256 totalGas;
        for (uint256 i; i < log.count; ++i) {
            ActionRecord memory action = log.records[i];
            string memory item = string.concat(prefix, "Action", vm.toString(i));
            vm.serializeString(key, string.concat(item, "Name"), action.name);
            vm.serializeAddress(key, string.concat(item, "Target"), action.target);
            vm.serializeUint(key, string.concat(item, "ValueWei"), action.value);
            vm.serializeBytes32(key, string.concat(item, "CalldataHash"), action.calldataHash);
            vm.serializeUint(key, string.concat(item, "GasUsed"), action.gasUsed);
            totalGas += action.gasUsed;
        }
        vm.serializeUint(key, string.concat(prefix, "MeasuredActionGasTotal"), totalGas);
    }

    function _serializeLaneA(string memory key, LaneAResult memory lane) internal returns (string memory json) {
        vm.serializeString(key, "laneAType", "A_PRODUCTION_BYTECODE");
        vm.serializeString(key, "laneAStatus", "BLOCKED_BY_PRODUCTION_MIN_RAISE");
        vm.serializeBool(key, "laneAProductionBytecode", true);
        vm.serializeUint(key, "laneATargetGenesisWei", TARGET_GENESIS);
        vm.serializeUint(key, "laneAMinExecutableTrancheWei", lane.minExecutableTranche);
        vm.serializeUint(key, "laneAProductionMinRaiseWei", lane.minRaise);
        vm.serializeBool(key, "laneALifecycleCapitalBlocked", true);
        vm.serializeBool(key, "laneALowRaiseOpenRejected", lane.lowRaiseOpenRejected);
        vm.serializeBytes32(key, "laneALowRaiseRevertHash", lane.lowRaiseRevertHash);
        vm.serializeUint(key, "laneAGraphGasUsed", lane.graphGasUsed);
        _serializeDeployment(key, "laneA", lane.deployment);
        _serializeActions(key, "laneA", lane.actions);
        json = vm.serializeBool(key, "laneAReceiptComplete", true);
    }

    function _serializeLaneB(string memory key, LaneBResult memory lane) internal returns (string memory json) {
        vm.serializeString(key, "laneBType", "B_NON_PRODUCTION_FLOOR_HARNESS");
        vm.serializeString(key, "laneBStatus", "PASS");
        vm.serializeBool(key, "laneBProductionBytecode", false);
        vm.serializeUint(key, "laneBSemanticDiffCount", 1);
        vm.serializeUint(key, "laneBGenesisWei", TARGET_GENESIS);
        vm.serializeUint(key, "laneBMinRaiseWei", lane.minRaise);
        vm.serializeUint(key, "laneBMinExecutableTrancheWei", lane.minExecutableTranche);
        vm.serializeUint(key, "laneBReservedFeeWei", lane.reservedFee);
        vm.serializeUint(key, "laneBBasketBudgetWei", lane.basketBudget);
        vm.serializeUint(key, "laneBTrancheCount", lane.trancheCount);
        vm.serializeUint(key, "laneBEqualTrancheWei", lane.trancheAmount);
        vm.serializeUint(key, "laneBTrancheTotalWei", lane.trancheTotal);
        vm.serializeBool(key, "laneBAllTranchesNonZero", lane.trancheAmount != 0);
        vm.serializeBool(key, "laneBAllTranchesDivisibleByFive", lane.trancheAmount % 5 == 0);
        vm.serializeUint(key, "laneBFounderSeedWei", lane.seedNotional);
        vm.serializeUint(key, "laneBSeedBasketWei", lane.seedBasketEth);
        vm.serializeUint(key, "laneBSeedLpBudgetWei", lane.seedLpBudget);
        vm.serializeUint(key, "laneBTokenId", lane.tokenId);
        vm.serializeUint(key, "laneBLiquidity", lane.liquidity);
        vm.serializeUint(key, "laneBLpNativeWei", lane.lpNative);
        vm.serializeUint(key, "laneBLpMetf", lane.lpMetf);
        vm.serializeUint(key, "laneBLockedMetf", lane.lockedMetf);
        vm.serializeBool(key, "laneBNftPermanentlyLocked", lane.nftPermanentlyLocked);
        vm.serializeUint(key, "laneBClaimedMetfA", lane.claimedA);
        vm.serializeUint(key, "laneBClaimedMetfB", lane.claimedB);
        vm.serializeUint(key, "laneBZapBuyShares", lane.zapBuyShares);
        vm.serializeUint(key, "laneBZapSellEthWei", lane.zapSellEth);
        vm.serializeUint(key, "laneBDirectRedeemShares", lane.directRedeemShares);
        for (uint256 i; i < 5; ++i) {
            vm.serializeUint(key, string.concat("laneBInKindPaid", vm.toString(i)), lane.inKindPaid[i]);
        }
        vm.serializeUint(key, "laneBGenesisFeeWei", lane.genesisFee);
        vm.serializeUint(key, "laneBZapBuyFeeWei", lane.zapBuyFee);
        vm.serializeUint(key, "laneBZapSellFeeWei", lane.zapSellFee);
        vm.serializeUint(key, "laneBCollectorFeesWei", lane.collectorFees);
        vm.serializeUint(key, "laneBGraphGasUsed", lane.graphGasUsed);
        _serializeDeployment(key, "laneB", lane.deployment);
        _serializeActions(key, "laneB", lane.actions);
        json = vm.serializeBool(key, "laneBFinalAccountingExact", lane.finalAccountingExact);
    }

    function _require(bool condition, bytes32 name) internal pure {
        if (!condition) revert SimulationInvariant(name);
    }
}
