// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {FeeCollector} from "../../src/FeeCollector.sol";
import {METF} from "../../src/METF.sol";
import {
    AdversarialGenesisEndpoint,
    AdversarialLiquidityLockEndpoint,
    AdversarialPositionManager,
    AdversarialSeedEscrowEndpoint,
    AdversarialToken
} from "../mocks/AdversarialTokens.sol";

/// @notice Stateful driver whose successful calls mirror every Vault ownership-unit transition.
contract SystemInvariantHandler is Test {
    struct RedeemSnapshot {
        uint256 supply;
        uint256[5] q;
        uint256[5] assets;
        uint256[5] ownerUnits;
    }

    struct RedeemContext {
        uint256 shares;
        uint256 hostileIndex;
        address claimOwner;
        bool hostile;
    }

    struct RedeemOutput {
        uint256[5] paid;
        uint256[5] deferred;
    }

    uint256 internal constant BOOTSTRAP_ASSETS = 1_000_000 ether;
    uint256 internal constant ACTOR_ASSETS = 1_000_000_000 ether;
    uint256 internal constant ACTOR_SHARES = 1_000_000 ether;
    uint256 internal constant MIN_ACTION_SHARES = 1e12;
    uint256 internal constant MAX_ACTION_SHARES = 10_000 ether;
    uint256 internal constant MAX_MINT_ASSETS = 10_000 ether;
    uint256 internal constant MAX_EXOGENOUS_ASSETS = 1_000 ether;

    BasketVault public immutable vault;
    METF public immutable metf;
    AdversarialGenesisEndpoint public immutable genesisEndpoint;
    FeeCollector public immutable feeCollector;
    address public immutable feeRecipient;
    AdversarialToken[5] internal _tokens;

    // Complete closed accounting set: the two bootstrap recipients plus every fuzz actor/claim owner.
    address[5] internal _accountedActors;
    address[4] internal _activeHolders;

    uint256 public ghostSupply;
    uint256[5] public ghostQ;

    uint256 public successfulBootstrap;
    uint256 public successfulMint;
    uint256 public successfulRedeem;
    uint256 public deferredClaim;
    uint256 public paidClaim;
    uint256 public fourHealthyPaid;
    uint256 public selectedUnitClaim;
    uint256 public successfulRateChecks;
    uint256 public successfulFeeCollection;
    uint256 public successfulFeeFlush;
    uint256 public exogenousDonations;
    uint256 public exogenousSlashes;

    bool public primed;

    error PrimeAlreadyRun();
    error AccountingMismatch();
    error RateDecreased();

    constructor(
        BasketVault vault_,
        METF metf_,
        AdversarialToken[5] memory tokens_,
        AdversarialGenesisEndpoint genesis_,
        FeeCollector feeCollector_,
        address feeRecipient_,
        address lock_,
        address[3] memory actors_
    ) {
        vault = vault_;
        metf = metf_;
        genesisEndpoint = genesis_;
        feeCollector = feeCollector_;
        feeRecipient = feeRecipient_;
        _tokens = tokens_;
        _accountedActors = [address(genesis_), lock_, actors_[0], actors_[1], actors_[2]];
        _activeHolders = [address(genesis_), actors_[0], actors_[1], actors_[2]];
    }

    /// @dev Creates real successful bootstrap, mint, healthy redeem, deferred-leg and partial-claim traces.
    function prime() external {
        if (primed) revert PrimeAlreadyRun();
        primed = true;

        address genesis = _accountedActors[0];
        uint256[5] memory bootstrapAmounts;
        for (uint256 i; i < 5; ++i) {
            bootstrapAmounts[i] = BOOTSTRAP_ASSETS;
            _tokens[i].mint(genesis, BOOTSTRAP_ASSETS);
            vm.prank(genesis);
            _tokens[i].approve(address(vault), type(uint256).max);
        }

        vm.prank(genesis);
        uint256[5] memory received = vault.bootstrap(bootstrapAmounts);
        uint256 supply = metf.totalSupply();
        if (supply != vault.GENESIS_TOTAL_SUPPLY()) revert AccountingMismatch();
        for (uint256 i; i < 5; ++i) {
            if (received[i] != BOOTSTRAP_ASSETS || _assetBalance(i) != BOOTSTRAP_ASSETS) {
                revert AccountingMismatch();
            }
            ghostQ[i] = supply;
        }
        ghostSupply = supply;
        successfulBootstrap = 1;

        // The real launch lifecycle moves from BootstrapOpen (4) to Live (5)
        // before public mint/redeem. Mirror that transition in the test double.
        genesisEndpoint.setState(5);

        for (uint256 a = 1; a < _activeHolders.length; ++a) {
            address actor = _activeHolders[a];
            for (uint256 i; i < 5; ++i) {
                _tokens[i].mint(actor, ACTOR_ASSETS);
                vm.prank(actor);
                _tokens[i].approve(address(vault), type(uint256).max);
            }
            vm.prank(genesis);
            if (!metf.transfer(actor, ACTOR_SHARES)) revert AccountingMismatch();
        }

        _mint(_activeHolders[1], 10 ether);
        _redeem(_activeHolders[2], 100 ether, false, 0, _activeHolders[2]);
        _redeem(_activeHolders[3], 100 ether, true, 0, _activeHolders[3]);

        uint256 available = vault.deferredUnits(_activeHolders[3], address(_tokens[0]));
        if (available < 2) revert AccountingMismatch();
        _claim(_activeHolders[3], 0, available / 2);

        uint256 feeAmount = 1 ether;
        vm.deal(address(this), feeAmount);
        feeCollector.recordProjectFee{value: feeAmount}(feeAmount);
        if (
            address(feeCollector).balance != feeAmount || feeCollector.recordedUnflushedFees() != feeAmount
                || feeCollector.totalProjectFeesReceived() != feeAmount
        ) revert AccountingMismatch();
        successfulFeeCollection = 1;

        uint256 recipientBefore = feeRecipient.balance;
        uint256 flushed = feeCollector.flush();
        if (
            flushed != feeAmount || feeRecipient.balance - recipientBefore != feeAmount
                || address(feeCollector).balance != 0 || feeCollector.recordedUnflushedFees() != 0
                || feeCollector.totalProjectFeesReceived() != feeAmount
        ) revert AccountingMismatch();
        successfulFeeFlush = 1;
    }

    function mint(uint256 actorSeed, uint256 amountSeed) external {
        address actor = _activeHolders[1 + (actorSeed % 3)];
        uint256 amount = _bounded(amountSeed, 1 ether, MAX_MINT_ASSETS);
        _mint(actor, amount);
    }

    function healthyRedeem(uint256 actorSeed, uint256 shareSeed) external {
        (address actor, uint256 shares) = _selectHolderAndShares(actorSeed, shareSeed);
        if (shares == 0) return;
        _redeem(actor, shares, false, 0, actor);
    }

    function deferOneLeg(uint256 actorSeed, uint256 tokenSeed, uint256 shareSeed, uint256 ownerSeed) external {
        (address actor, uint256 shares) = _selectHolderAndShares(actorSeed, shareSeed);
        if (shares == 0) return;
        uint256 tokenIndex = tokenSeed % 5;
        address claimOwner = _accountedActors[ownerSeed % _accountedActors.length];
        _redeem(actor, shares, true, tokenIndex, claimOwner);
    }

    function claimSelected(uint256 ownerSeed, uint256 tokenSeed, uint256 unitsSeed) external {
        uint256 start = ((ownerSeed % 25) + (tokenSeed % 25)) % 25;
        for (uint256 offset; offset < 25; ++offset) {
            uint256 slot = (start + offset) % 25;
            uint256 ownerIndex = slot / 5;
            uint256 tokenIndex = slot % 5;
            address owner = _accountedActors[ownerIndex];
            uint256 available = vault.deferredUnits(owner, address(_tokens[tokenIndex]));
            if (available == 0) continue;

            uint256 units = 1 + (unitsSeed % available);
            (bool queryable,,, uint256 payout) = vault.previewClaim(owner, address(_tokens[tokenIndex]), units);
            if (!queryable || payout == 0) {
                units = available;
                (queryable,,, payout) = vault.previewClaim(owner, address(_tokens[tokenIndex]), units);
            }
            if (!queryable || payout == 0) return;
            _claim(owner, tokenIndex, units);
            return;
        }
    }

    /// @notice Explicit assets-only exogenous transition; ownership units must remain unchanged.
    function donate(uint256 tokenSeed, uint256 amountSeed) external {
        uint256 tokenIndex = tokenSeed % 5;
        uint256 amount = _bounded(amountSeed, 1, MAX_EXOGENOUS_ASSETS);
        uint256 supplyBefore = metf.totalSupply();
        uint256 qBefore = _effectiveSupply(tokenIndex);
        uint256 assetsBefore = _assetBalance(tokenIndex);

        _tokens[tokenIndex].mint(address(vault), amount);

        if (
            metf.totalSupply() != supplyBefore || _effectiveSupply(tokenIndex) != qBefore
                || _assetBalance(tokenIndex) != assetsBefore + amount
        ) revert AccountingMismatch();
        ++exogenousDonations;
    }

    /// @notice Explicit assets-only negative rebase; bounded so action quotes remain non-zero.
    function slash(uint256 tokenSeed, uint256 amountSeed) external {
        uint256 tokenIndex = tokenSeed % 5;
        uint256 assetsBefore = _assetBalance(tokenIndex);
        uint256 maxSlash = Math.min(assetsBefore / 1_000, MAX_EXOGENOUS_ASSETS);
        if (maxSlash == 0) return;
        uint256 amount = 1 + (amountSeed % maxSlash);
        uint256 supplyBefore = metf.totalSupply();
        uint256 qBefore = _effectiveSupply(tokenIndex);

        _tokens[tokenIndex].burn(address(vault), amount);

        if (
            metf.totalSupply() != supplyBefore || _effectiveSupply(tokenIndex) != qBefore
                || _assetBalance(tokenIndex) != assetsBefore - amount
        ) revert AccountingMismatch();
        ++exogenousSlashes;
    }

    function accountedActorCount() external pure returns (uint256) {
        return 5;
    }

    function accountedActorAt(uint256 index) external view returns (address) {
        return _accountedActors[index];
    }

    function tokenAt(uint256 index) external view returns (address) {
        return address(_tokens[index]);
    }

    function _mint(address actor, uint256 amount) internal {
        uint256 supplyBefore = metf.totalSupply();
        uint256[5] memory qBefore;
        uint256[5] memory assetsBefore;
        uint256[5] memory offered;
        uint256 expectedShares = type(uint256).max;
        for (uint256 i; i < 5; ++i) {
            qBefore[i] = _effectiveSupply(i);
            assetsBefore[i] = _assetBalance(i);
            offered[i] = amount;
            expectedShares = Math.min(
                expectedShares,
                Math.mulDiv(amount, qBefore[i] + vault.VIRTUAL_SHARES(), assetsBefore[i] + vault.VIRTUAL_ASSET())
            );
        }

        vm.prank(actor);
        try vault.mint(offered, 1, actor) returns (uint256 shares, uint256[5] memory used) {
            if (shares == 0 || shares != expectedShares || metf.totalSupply() != supplyBefore + shares) {
                revert AccountingMismatch();
            }
            ghostSupply += shares;
            for (uint256 i; i < 5; ++i) {
                uint256 assetsAfter = _assetBalance(i);
                uint256 qAfter = _effectiveSupply(i);
                uint256 expectedUsed = Math.mulDiv(
                    shares,
                    assetsBefore[i] + vault.VIRTUAL_ASSET(),
                    qBefore[i] + vault.VIRTUAL_SHARES(),
                    Math.Rounding.Ceil
                );
                if (
                    used[i] != expectedUsed || assetsAfter != assetsBefore[i] + expectedUsed
                        || qAfter != qBefore[i] + shares
                ) {
                    revert AccountingMismatch();
                }
                _assertRateNotLower(
                    assetsAfter + vault.VIRTUAL_ASSET(),
                    qAfter + vault.VIRTUAL_SHARES(),
                    assetsBefore[i] + vault.VIRTUAL_ASSET(),
                    qBefore[i] + vault.VIRTUAL_SHARES()
                );
                ghostQ[i] += shares;
                ++successfulRateChecks;
            }
            ++successfulMint;
        } catch {}
    }

    function _redeem(address actor, uint256 shares, bool hostile, uint256 hostileIndex, address claimOwner) internal {
        RedeemSnapshot memory before = _redeemSnapshot(claimOwner);

        if (hostile) _tokens[hostileIndex].setPaused(true);
        uint256[5] memory minimums;
        vm.prank(actor);
        try vault.redeem(shares, minimums, actor, claimOwner) returns (
            uint256[5] memory paid, uint256[5] memory deferred
        ) {
            if (hostile) _tokens[hostileIndex].setPaused(false);
            if (metf.totalSupply() != before.supply - shares) revert AccountingMismatch();
            ghostSupply -= shares;
            RedeemContext memory context =
                RedeemContext({shares: shares, hostileIndex: hostileIndex, claimOwner: claimOwner, hostile: hostile});
            RedeemOutput memory output = RedeemOutput({paid: paid, deferred: deferred});
            uint256 healthyPaid = _recordRedeemLegs(before, context, output);

            if (hostile) {
                if (healthyPaid != 4) revert AccountingMismatch();
                ++deferredClaim;
                ++fourHealthyPaid;
            } else {
                if (healthyPaid != 5) revert AccountingMismatch();
                ++successfulRedeem;
            }
        } catch {
            if (hostile) _tokens[hostileIndex].setPaused(false);
        }
    }

    function _recordRedeemLegs(RedeemSnapshot memory before, RedeemContext memory context, RedeemOutput memory output)
        internal
        returns (uint256 healthyPaid)
    {
        for (uint256 i; i < 5; ++i) {
            uint256 assetsAfter = _assetBalance(i);
            uint256 qAfter = _effectiveSupply(i);
            uint256 expectedPayout = Math.mulDiv(before.assets[i], context.shares, before.q[i]);
            uint256 ownerUnitsAfter = vault.deferredUnits(context.claimOwner, address(_tokens[i]));
            if (context.hostile && i == context.hostileIndex) {
                if (
                    expectedPayout == 0 || output.paid[i] != 0 || output.deferred[i] != context.shares
                        || assetsAfter != before.assets[i] || qAfter != before.q[i]
                        || ownerUnitsAfter != before.ownerUnits[i] + context.shares
                ) revert AccountingMismatch();
            } else {
                if (
                    expectedPayout == 0 || output.paid[i] != expectedPayout || output.deferred[i] != 0
                        || assetsAfter != before.assets[i] - expectedPayout || qAfter != before.q[i] - context.shares
                        || ownerUnitsAfter != before.ownerUnits[i]
                ) revert AccountingMismatch();
                _assertRateNotLower(assetsAfter, qAfter, before.assets[i], before.q[i]);
                ghostQ[i] -= context.shares;
                ++healthyPaid;
                ++successfulRateChecks;
            }
        }
    }

    function _redeemSnapshot(address claimOwner) internal view returns (RedeemSnapshot memory before) {
        before.supply = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            before.q[i] = _effectiveSupply(i);
            before.assets[i] = _assetBalance(i);
            before.ownerUnits[i] = vault.deferredUnits(claimOwner, address(_tokens[i]));
        }
    }

    function _claim(address owner, uint256 tokenIndex, uint256 units) internal {
        address token = address(_tokens[tokenIndex]);
        uint256 supplyBefore = metf.totalSupply();
        uint256 qBefore = _effectiveSupply(tokenIndex);
        uint256 assetsBefore = _assetBalance(tokenIndex);
        uint256 ownerUnitsBefore = vault.deferredUnits(owner, token);
        if (units == 0 || units > ownerUnitsBefore) revert AccountingMismatch();

        vm.prank(owner);
        try vault.claim(token, units, owner, 0) returns (uint256 debit, uint256 credit) {
            uint256 assetsAfter = _assetBalance(tokenIndex);
            uint256 qAfter = _effectiveSupply(tokenIndex);
            uint256 expectedPayout = Math.mulDiv(assetsBefore, units, qBefore);
            if (
                expectedPayout == 0 || debit != expectedPayout || credit != expectedPayout
                    || metf.totalSupply() != supplyBefore || assetsAfter != assetsBefore - debit
                    || qAfter != qBefore - units || vault.deferredUnits(owner, token) != ownerUnitsBefore - units
            ) revert AccountingMismatch();

            _assertRateNotLower(assetsAfter, qAfter, assetsBefore, qBefore);
            ghostQ[tokenIndex] -= units;
            ++successfulRateChecks;
            if (units < ownerUnitsBefore) ++selectedUnitClaim;
            ++paidClaim;
        } catch {}
    }

    function _selectHolderAndShares(uint256 actorSeed, uint256 shareSeed)
        internal
        view
        returns (address actor, uint256 shares)
    {
        uint256 start = actorSeed % _activeHolders.length;
        for (uint256 offset; offset < _activeHolders.length; ++offset) {
            actor = _activeHolders[(start + offset) % _activeHolders.length];
            uint256 balance = metf.balanceOf(actor);
            uint256 maximum = Math.min(balance, MAX_ACTION_SHARES);
            if (maximum < MIN_ACTION_SHARES) continue;
            shares = MIN_ACTION_SHARES + (shareSeed % (maximum - MIN_ACTION_SHARES + 1));
            return (actor, shares);
        }
        return (address(0), 0);
    }

    function _effectiveSupply(uint256 tokenIndex) internal view returns (uint256) {
        return metf.totalSupply() + vault.totalDeferredUnits(address(_tokens[tokenIndex]));
    }

    function _assetBalance(uint256 tokenIndex) internal view returns (uint256) {
        return _tokens[tokenIndex].rawBalanceOf(address(vault));
    }

    function _assertRateNotLower(uint256 assetsAfter, uint256 unitsAfter, uint256 assetsBefore, uint256 unitsBefore)
        internal
        pure
    {
        (uint256 afterHigh, uint256 afterLow) = Math.mul512(assetsAfter, unitsBefore);
        (uint256 beforeHigh, uint256 beforeLow) = Math.mul512(assetsBefore, unitsAfter);
        if (afterHigh < beforeHigh || (afterHigh == beforeHigh && afterLow < beforeLow)) revert RateDecreased();
    }

    function _bounded(uint256 value, uint256 minimum, uint256 maximum) internal pure returns (uint256) {
        return minimum + (value % (maximum - minimum + 1));
    }
}

contract SystemInvariantTest is StdInvariant, Test {
    BasketVault internal vault;
    METF internal metf;
    SystemInvariantHandler internal handler;
    FeeCollector internal feeCollector;
    AdversarialToken[5] internal tokens;

    address internal guardian = makeAddr("guardian");
    address internal setupAuthority = makeAddr("setupAuthority");
    address[3] internal actors = [makeAddr("alice"), makeAddr("bob"), makeAddr("carol")];

    AdversarialGenesisEndpoint internal genesis;
    AdversarialPositionManager internal positionManager;
    AdversarialSeedEscrowEndpoint internal seedEscrow;
    AdversarialLiquidityLockEndpoint internal lock;

    function setUp() public {
        address[5] memory basket;
        for (uint256 i; i < 5; ++i) {
            tokens[i] = new AdversarialToken(
                string.concat("Invariant Coin ", vm.toString(i)), string.concat("INV", vm.toString(i))
            );
            basket[i] = address(tokens[i]);
        }

        uint256 nextNonce = vm.getNonce(address(this));
        address predictedMetf = vm.computeCreateAddress(address(this), nextNonce);
        address predictedGenesis = vm.computeCreateAddress(address(this), nextNonce + 1);
        address predictedPositionManager = vm.computeCreateAddress(address(this), nextNonce + 2);
        address predictedSeedEscrow = vm.computeCreateAddress(address(this), nextNonce + 3);
        address predictedLock = vm.computeCreateAddress(address(this), nextNonce + 4);
        address predictedVault = vm.computeCreateAddress(address(this), nextNonce + 5);

        metf = new METF("Meme ETF", "mETF", predictedVault);
        genesis = new AdversarialGenesisEndpoint(predictedVault, address(metf));
        positionManager = new AdversarialPositionManager();
        seedEscrow = new AdversarialSeedEscrowEndpoint(predictedVault, address(genesis));
        lock = new AdversarialLiquidityLockEndpoint(address(positionManager), address(seedEscrow));
        seedEscrow.setLock(address(lock));

        assertEq(address(metf), predictedMetf);
        assertEq(address(genesis), predictedGenesis);
        assertEq(address(positionManager), predictedPositionManager);
        assertEq(address(seedEscrow), predictedSeedEscrow);
        assertEq(address(lock), predictedLock);

        bytes32 commitment = _systemCommitment(
            predictedVault,
            address(metf),
            address(genesis),
            address(lock),
            address(positionManager),
            address(seedEscrow)
        );
        vault = new BasketVault(basket, guardian, setupAuthority, commitment);
        assertEq(address(vault), predictedVault);

        vm.prank(setupAuthority);
        vault.configureSystem(address(metf), address(genesis), address(lock));

        feeCollector = new FeeCollector(actors[0], address(this));
        handler =
            new SystemInvariantHandler(vault, metf, tokens, genesis, feeCollector, actors[0], address(lock), actors);
        feeCollector.configureSources(address(handler), address(positionManager), address(genesis));
        feeCollector.finalizeSources();
        handler.prime();

        bytes4[] memory selectors = new bytes4[](6);
        selectors[0] = SystemInvariantHandler.mint.selector;
        selectors[1] = SystemInvariantHandler.healthyRedeem.selector;
        selectors[2] = SystemInvariantHandler.deferOneLeg.selector;
        selectors[3] = SystemInvariantHandler.claimSelected.selector;
        selectors[4] = SystemInvariantHandler.donate.selector;
        selectors[5] = SystemInvariantHandler.slash.selector;
        targetContract(address(handler));
        targetSelector(FuzzSelector({addr: address(handler), selectors: selectors}));
    }

    function invariant_requiredTransitionsAreNonVacuous() public view {
        assertTrue(handler.primed());
        assertGt(metf.totalSupply(), 0);
        assertGt(handler.successfulBootstrap(), 0);
        assertGt(handler.successfulMint(), 0);
        assertGt(handler.successfulRedeem(), 0);
        assertGt(handler.deferredClaim(), 0);
        assertGt(handler.paidClaim(), 0);
        assertGt(handler.fourHealthyPaid(), 0);
        assertGt(handler.selectedUnitClaim(), 0);
        assertGt(handler.successfulRateChecks(), 0);
        assertGt(handler.successfulFeeCollection(), 0);
        assertGt(handler.successfulFeeFlush(), 0);
    }

    function invariant_metfSupplyHasNoPhantomOwners() public view {
        uint256 sum;
        for (uint256 i; i < handler.accountedActorCount(); ++i) {
            sum += metf.balanceOf(handler.accountedActorAt(i));
        }
        assertEq(sum, metf.totalSupply());
        assertEq(handler.ghostSupply(), metf.totalSupply());
    }

    function invariant_eachTokenHasExactOwnershipUnits() public view {
        uint256 supply = metf.totalSupply();
        for (uint256 i; i < 5; ++i) {
            address token = handler.tokenAt(i);
            uint256 summedUnits;
            for (uint256 a; a < handler.accountedActorCount(); ++a) {
                summedUnits += vault.deferredUnits(handler.accountedActorAt(a), token);
            }
            assertEq(summedUnits, vault.totalDeferredUnits(token));
            assertEq(handler.ghostQ(i), supply + summedUnits);
        }
    }

    function invariant_bootstrapSupplyAndLockRemainLive() public view {
        assertTrue(vault.bootstrapped());
        assertGe(metf.totalSupply(), metf.balanceOf(address(lock)));
        assertEq(metf.balanceOf(address(lock)), vault.LOCKED_BOOTSTRAP_SHARES());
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
