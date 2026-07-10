// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {BasketVault} from "../../src/BasketVault.sol";
import {METF} from "../../src/METF.sol";
import {MeasuredTransfer} from "../../src/libraries/MeasuredTransfer.sol";

contract MockSystemEndpoint {}

contract MockGenesisEndpoint {
    address public immutable vault;
    address public immutable metf;
    uint8 public state = 5;

    constructor(address vault_, address metf_) {
        vault = vault_;
        metf = metf_;
    }

    function setState(uint8 state_) external {
        state = state_;
    }
}

contract MockPositionManager {}

contract MockSeedEscrowEndpoint {
    address public immutable vault;
    address public immutable genesisEscrow;
    address public lock;

    constructor(address vault_, address genesisEscrow_) {
        vault = vault_;
        genesisEscrow = genesisEscrow_;
    }

    function setLock(address lock_) external {
        lock = lock_;
    }
}

contract MockLiquidityLockEndpoint {
    address public immutable positionManager;
    address public immutable seedEscrow;

    constructor(address positionManager_, address seedEscrow_) {
        positionManager = positionManager_;
        seedEscrow = seedEscrow_;
    }
}

contract VaultTestToken {
    enum ReturnStyle {
        True,
        False,
        None,
        Malformed,
        Huge
    }

    string public name;
    string public symbol;
    uint8 public constant decimals = 18;

    mapping(address => uint256) private _balances;
    mapping(address => mapping(address => uint256)) public allowance;

    ReturnStyle public returnStyle;
    uint16 public pullFeeBps;
    uint16 public pushFeeBps;
    bool public pushLimitEnabled;
    uint256 public pushDebitLimit;
    uint256 public pushExtraDebit;
    bool public pushReverts;
    bool public transferGasBurn;
    bool public transferFromGasBurn;
    bool public balanceReverts;
    bool public balanceGasBurn;
    bool public balanceGasBurnAfterTransfer;
    bool public malformedBalanceReturn;
    bool public hugeBalanceReturn;
    uint256 public balanceGasWaste;
    bool public customPullEnabled;
    uint256 public customPullDebit;
    uint256 public customPullCredit;
    uint256 public pullSenderIncrease;
    address public callbackTarget;
    bytes public callbackData;
    bool public lastCallbackSuccess;
    bytes4 public lastCallbackError;

    constructor(string memory name_, string memory symbol_) {
        name = name_;
        symbol = symbol_;
    }

    function mint(address to, uint256 amount) external {
        _balances[to] += amount;
    }

    function burn(address from, uint256 amount) external {
        _balances[from] -= amount;
    }

    function balanceOf(address account) external view returns (uint256 value) {
        if (balanceReverts) revert("balance blocked");
        if (balanceGasBurn) {
            assembly {
                for {} 1 {} {}
            }
        }
        uint256 gasWaste = balanceGasWaste;
        if (gasWaste != 0) {
            uint256 startGas = gasleft();
            while (startGas - gasleft() < gasWaste) {}
        }
        value = _balances[account];
        if (malformedBalanceReturn) {
            assembly ("memory-safe") {
                mstore(0, value)
                return(0, 0x1f)
            }
        }
        if (hugeBalanceReturn) {
            assembly ("memory-safe") {
                mstore(0, value)
                return(0, 0x10000)
            }
        }
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function setReturnStyle(ReturnStyle style) external {
        returnStyle = style;
    }

    function setPullFeeBps(uint16 feeBps) external {
        pullFeeBps = feeBps;
    }

    function setPushFeeBps(uint16 feeBps) external {
        pushFeeBps = feeBps;
    }

    function setPushDebitLimit(bool enabled, uint256 limit) external {
        pushLimitEnabled = enabled;
        pushDebitLimit = limit;
    }

    function setPushExtraDebit(uint256 extraDebit) external {
        pushExtraDebit = extraDebit;
    }

    function setPushReverts(bool status) external {
        pushReverts = status;
    }

    function setTransferGasBurn(bool status) external {
        transferGasBurn = status;
    }

    function setTransferFromGasBurn(bool status) external {
        transferFromGasBurn = status;
    }

    function setBalanceGasBurn(bool status) external {
        balanceGasBurn = status;
    }

    function setBalanceReverts(bool status) external {
        balanceReverts = status;
    }

    function setBalanceGasBurnAfterTransfer(bool status) external {
        balanceGasBurnAfterTransfer = status;
    }

    function setHugeBalanceReturn(bool status) external {
        hugeBalanceReturn = status;
    }

    function setMalformedBalanceReturn(bool status) external {
        malformedBalanceReturn = status;
    }

    function setBalanceGasWaste(uint256 amount) external {
        balanceGasWaste = amount;
    }

    function setCustomPull(bool enabled, uint256 debit, uint256 credit, uint256 senderIncrease) external {
        customPullEnabled = enabled;
        customPullDebit = debit;
        customPullCredit = credit;
        pullSenderIncrease = senderIncrease;
    }

    function setCallback(address target, bytes calldata data) external {
        callbackTarget = target;
        callbackData = data;
        lastCallbackSuccess = false;
        lastCallbackError = bytes4(0);
    }

    function clearCallback() external {
        callbackTarget = address(0);
        delete callbackData;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        if (pushReverts) revert("push blocked");
        if (transferGasBurn) {
            assembly {
                for {} 1 {} {}
            }
        }

        uint256 debit = pushLimitEnabled ? Math.min(amount, pushDebitLimit) : amount;
        debit += pushExtraDebit;
        _balances[msg.sender] -= debit;
        uint256 credit = debit - Math.mulDiv(debit, pushFeeBps, 10_000);
        _balances[to] += credit;
        _callback();
        if (balanceGasBurnAfterTransfer) balanceGasBurn = true;
        return _respond();
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        if (transferFromGasBurn) {
            assembly {
                for {} 1 {} {}
            }
        }
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) allowance[from][msg.sender] = allowed - amount;

        uint256 debit = customPullEnabled ? customPullDebit : amount;
        uint256 credit = customPullEnabled ? customPullCredit : amount - Math.mulDiv(amount, pullFeeBps, 10_000);
        _balances[from] = _balances[from] - debit + pullSenderIncrease;
        _balances[to] += credit;
        _callback();
        return _respond();
    }

    function _callback() internal {
        address target = callbackTarget;
        if (target == address(0)) return;
        bytes memory data = callbackData;
        (bool success, bytes memory result) = target.call(data);
        lastCallbackSuccess = success;
        if (!success && result.length >= 4) {
            bytes4 selector;
            assembly ("memory-safe") {
                selector := mload(add(result, 0x20))
            }
            lastCallbackError = selector;
        }
    }

    function _respond() internal view returns (bool) {
        ReturnStyle style = returnStyle;
        if (style == ReturnStyle.None) {
            assembly {
                return(0, 0)
            }
        }
        if (style == ReturnStyle.Malformed) {
            assembly {
                mstore(0, 1)
                return(31, 1)
            }
        }
        if (style == ReturnStyle.Huge) {
            assembly ("memory-safe") {
                mstore(0, 1)
                return(0, 0x10000)
            }
        }
        return style == ReturnStyle.True;
    }
}

abstract contract BasketVaultTestBase is Test {
    address internal guardian = makeAddr("guardian");
    address internal setupAuthority = makeAddr("setupAuthority");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal outsider = makeAddr("outsider");

    VaultTestToken[5] internal coins;
    address[5] internal basketTokens;
    MockGenesisEndpoint internal genesisEndpoint;
    MockPositionManager internal positionManagerEndpoint;
    MockSeedEscrowEndpoint internal seedEscrowEndpoint;
    MockLiquidityLockEndpoint internal lockEndpoint;
    BasketVault internal vault;
    METF internal metf;

    function setUp() public virtual {
        for (uint256 i; i < 5; ++i) {
            coins[i] = new VaultTestToken(string.concat("Coin ", vm.toString(i)), string.concat("C", vm.toString(i)));
            basketTokens[i] = address(coins[i]);
        }

        uint256 nextNonce = vm.getNonce(address(this));
        address predictedMetf = vm.computeCreateAddress(address(this), nextNonce);
        address predictedGenesis = vm.computeCreateAddress(address(this), nextNonce + 1);
        address predictedPositionManager = vm.computeCreateAddress(address(this), nextNonce + 2);
        address predictedSeedEscrow = vm.computeCreateAddress(address(this), nextNonce + 3);
        address predictedLock = vm.computeCreateAddress(address(this), nextNonce + 4);
        address predictedVault = vm.computeCreateAddress(address(this), nextNonce + 5);

        metf = new METF("Meme ETF", "mETF", predictedVault);
        genesisEndpoint = new MockGenesisEndpoint(predictedVault, address(metf));
        positionManagerEndpoint = new MockPositionManager();
        seedEscrowEndpoint = new MockSeedEscrowEndpoint(predictedVault, address(genesisEndpoint));
        lockEndpoint = new MockLiquidityLockEndpoint(address(positionManagerEndpoint), address(seedEscrowEndpoint));
        seedEscrowEndpoint.setLock(address(lockEndpoint));
        assertEq(address(metf), predictedMetf);
        assertEq(address(genesisEndpoint), predictedGenesis);
        assertEq(address(positionManagerEndpoint), predictedPositionManager);
        assertEq(address(seedEscrowEndpoint), predictedSeedEscrow);
        assertEq(address(lockEndpoint), predictedLock);

        bytes32 commitment = _systemCommitment(
            predictedVault,
            address(metf),
            address(genesisEndpoint),
            address(lockEndpoint),
            address(positionManagerEndpoint),
            address(seedEscrowEndpoint)
        );
        vault = new BasketVault(basketTokens, guardian, setupAuthority, commitment);
        assertEq(address(vault), predictedVault);

        vm.prank(setupAuthority);
        vault.configureSystem(address(metf), address(genesisEndpoint), address(lockEndpoint));

        _fundAndApprove(address(genesisEndpoint), 1_000_000 ether);
    }

    function _amounts(uint256 a, uint256 b, uint256 c, uint256 d, uint256 e)
        internal
        pure
        returns (uint256[5] memory amounts)
    {
        amounts = [a, b, c, d, e];
    }

    function _bootstrapDefault() internal returns (uint256[5] memory amounts) {
        amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);
        vm.prank(address(genesisEndpoint));
        vault.bootstrap(amounts);
    }

    function _fundAndApprove(address account, uint256 amount) internal {
        for (uint256 i; i < 5; ++i) {
            coins[i].mint(account, amount);
            vm.prank(account);
            coins[i].approve(address(vault), type(uint256).max);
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

enum GraphCorruption {
    None,
    GenesisMetf,
    SeedVault,
    SeedGenesis,
    SeedLock,
    CodelessPositionManager,
    CodelessSeedEscrow,
    DuplicatePositionAndSeed
}

struct GraphFixture {
    BasketVault vault;
    METF metf;
    address genesis;
    address lock;
    address positionManager;
    address seedEscrow;
}

contract BasketVaultBootstrapTest is BasketVaultTestBase {
    function test_ConstructorStoresExactlyFiveImmutableConstituents() public view {
        address[5] memory stored = vault.basket();
        for (uint256 i; i < 5; ++i) {
            assertEq(stored[i], basketTokens[i]);
            assertTrue(vault.isConstituent(basketTokens[i]));
        }
    }

    function test_ConstructorRejectsZeroDuplicateAndCodeLessConstituents() public {
        address[5] memory invalid = basketTokens;
        invalid[4] = address(0);
        vm.expectRevert(BasketVault.InvalidConstituent.selector);
        new BasketVault(invalid, guardian, setupAuthority, bytes32(uint256(1)));

        invalid = basketTokens;
        invalid[4] = invalid[0];
        vm.expectRevert(BasketVault.DuplicateConstituent.selector);
        new BasketVault(invalid, guardian, setupAuthority, bytes32(uint256(1)));

        invalid = basketTokens;
        invalid[4] = makeAddr("codeLessConstituent");
        vm.expectRevert(BasketVault.InvalidConstituent.selector);
        new BasketVault(invalid, guardian, setupAuthority, bytes32(uint256(1)));
    }

    function test_ConstructorRejectsZeroGuardianAndSetupAuthority() public {
        vm.expectRevert(BasketVault.ZeroAddress.selector);
        new BasketVault(basketTokens, address(0), setupAuthority, bytes32(uint256(1)));

        vm.expectRevert(BasketVault.ZeroAddress.selector);
        new BasketVault(basketTokens, guardian, address(0), bytes32(uint256(1)));

        vm.expectRevert(BasketVault.InvalidSystemCommitment.selector);
        new BasketVault(basketTokens, guardian, setupAuthority, bytes32(0));
    }

    function test_ConfigureSystemBindsGraphOnceAndDeletesSetupAuthority() public view {
        assertEq(
            vault.systemCommitment(),
            _systemCommitment(
                address(vault),
                address(metf),
                address(genesisEndpoint),
                address(lockEndpoint),
                address(positionManagerEndpoint),
                address(seedEscrowEndpoint)
            )
        );
        assertEq(address(vault.metf()), address(metf));
        assertEq(vault.genesisEscrow(), address(genesisEndpoint));
        assertEq(vault.liquidityLock(), address(lockEndpoint));
        assertTrue(vault.configured());
        assertEq(vault.setupAuthority(), address(0));
        assertEq(vault.positionManager(), address(positionManagerEndpoint));
        assertEq(vault.liquiditySeedEscrow(), address(seedEscrowEndpoint));
        assertEq(vault.metfCodehash(), address(metf).codehash);
        assertEq(vault.genesisEscrowCodehash(), address(genesisEndpoint).codehash);
        assertEq(vault.liquidityLockCodehash(), address(lockEndpoint).codehash);
        assertEq(vault.positionManagerCodehash(), address(positionManagerEndpoint).codehash);
        assertEq(vault.liquiditySeedEscrowCodehash(), address(seedEscrowEndpoint).codehash);
        assertEq(
            vault.systemCommitment(),
            vault.computeSystemCommitment(
                block.chainid,
                address(vault),
                address(metf),
                address(metf).codehash,
                address(genesisEndpoint),
                address(genesisEndpoint).codehash,
                address(lockEndpoint),
                address(lockEndpoint).codehash,
                address(positionManagerEndpoint),
                address(positionManagerEndpoint).codehash,
                address(seedEscrowEndpoint),
                address(seedEscrowEndpoint).codehash
            )
        );
    }

    function test_ConfigureSystemRejectsUnauthorizedOrInvalidGraph() public {
        uint256 nextNonce = vm.getNonce(address(this));
        address predictedFresh = vm.computeCreateAddress(address(this), nextNonce + 5);
        METF freshMetf = new METF("Fresh", "FRSH", predictedFresh);
        MockGenesisEndpoint genesis = new MockGenesisEndpoint(predictedFresh, address(freshMetf));
        MockPositionManager positionManager = new MockPositionManager();
        MockSeedEscrowEndpoint seedEscrow = new MockSeedEscrowEndpoint(predictedFresh, address(genesis));
        MockLiquidityLockEndpoint lock = new MockLiquidityLockEndpoint(address(positionManager), address(seedEscrow));
        seedEscrow.setLock(address(lock));
        BasketVault fresh = new BasketVault(
            basketTokens,
            guardian,
            setupAuthority,
            _systemCommitment(
                predictedFresh,
                address(freshMetf),
                address(genesis),
                address(lock),
                address(positionManager),
                address(seedEscrow)
            )
        );
        assertEq(address(fresh), predictedFresh);

        vm.prank(outsider);
        vm.expectRevert(BasketVault.OnlySetupAuthority.selector);
        fresh.configureSystem(address(freshMetf), address(genesis), address(lock));

        vm.startPrank(setupAuthority);
        vm.expectRevert(BasketVault.InvalidSystemContract.selector);
        fresh.configureSystem(address(freshMetf), outsider, address(lock));

        METF wrongMetf = new METF("Wrong", "WRNG", address(vault));
        vm.expectRevert(BasketVault.InvalidMetfVault.selector);
        fresh.configureSystem(address(wrongMetf), address(genesis), address(lock));

        MockGenesisEndpoint wrongGenesis = new MockGenesisEndpoint(address(vault), address(freshMetf));
        vm.expectRevert(BasketVault.InvalidSystemGraph.selector);
        fresh.configureSystem(address(freshMetf), address(wrongGenesis), address(lock));

        MockSeedEscrowEndpoint wrongSeed = new MockSeedEscrowEndpoint(address(fresh), address(genesis));
        MockLiquidityLockEndpoint wrongLock =
            new MockLiquidityLockEndpoint(address(positionManager), address(wrongSeed));
        wrongSeed.setLock(address(lock));
        vm.expectRevert(BasketVault.InvalidSystemCommitment.selector);
        fresh.configureSystem(address(freshMetf), address(genesis), address(wrongLock));
        vm.stopPrank();
    }

    function test_ConfigureSystemCannotRunTwice() public {
        vm.prank(setupAuthority);
        vm.expectRevert(BasketVault.OnlySetupAuthority.selector);
        vault.configureSystem(address(metf), address(genesisEndpoint), address(lockEndpoint));
    }

    function test_ConfigureSystemRejectsEveryIndependentReciprocalGraphCorruption() public {
        _assertGraphConfigurationRejected(GraphCorruption.GenesisMetf);
        _assertGraphConfigurationRejected(GraphCorruption.SeedVault);
        _assertGraphConfigurationRejected(GraphCorruption.SeedGenesis);
        _assertGraphConfigurationRejected(GraphCorruption.SeedLock);
        _assertGraphConfigurationRejected(GraphCorruption.CodelessPositionManager);
        _assertGraphConfigurationRejected(GraphCorruption.CodelessSeedEscrow);
        _assertGraphConfigurationRejected(GraphCorruption.DuplicatePositionAndSeed);
    }

    function test_ConfigureSystemRejectsCommitmentMismatchWithoutConsumingSetupAuthority() public {
        GraphFixture memory graph = _deployGraph(GraphCorruption.None, false);

        vm.prank(setupAuthority);
        vm.expectRevert(BasketVault.InvalidSystemCommitment.selector);
        graph.vault.configureSystem(address(graph.metf), graph.genesis, graph.lock);

        assertFalse(graph.vault.configured());
        assertEq(graph.vault.setupAuthority(), setupAuthority);
    }

    function test_BootstrapRechecksEveryCommittedRuntimeCodehash() public {
        address[5] memory nodes = [
            address(metf),
            address(genesisEndpoint),
            address(lockEndpoint),
            address(positionManagerEndpoint),
            address(seedEscrowEndpoint)
        ];
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);

        for (uint256 i; i < 5; ++i) {
            bytes memory originalCode = nodes[i].code;
            vm.etch(nodes[i], hex"00");
            vm.prank(address(genesisEndpoint));
            vm.expectRevert(BasketVault.SystemCodehashChanged.selector);
            vault.bootstrap(amounts);
            vm.etch(nodes[i], originalCode);

            assertFalse(vault.bootstrapped());
            assertEq(metf.totalSupply(), 0);
        }
    }

    function test_OnlyFinalizedGenesisCanBootstrapAndBootstrapIsOneShot() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);

        vm.prank(outsider);
        vm.expectRevert(BasketVault.OnlyGenesis.selector);
        vault.bootstrap(amounts);

        vm.prank(address(genesisEndpoint));
        vault.bootstrap(amounts);

        vm.prank(address(genesisEndpoint));
        vm.expectRevert(BasketVault.AlreadyBootstrapped.selector);
        vault.bootstrap(amounts);
    }

    function test_BootstrapRequiresEveryMeasuredLegAndMintsNothingOnFailure() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 0);

        vm.prank(address(genesisEndpoint));
        vm.expectRevert(BasketVault.ZeroAmount.selector);
        vault.bootstrap(amounts);

        assertEq(metf.totalSupply(), 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), 0);
        }
    }

    function test_BootstrapRequiresMinimumActualBalancePerLeg() public {
        uint256 minimum = vault.MIN_BOOTSTRAP_ASSET();
        uint256[5] memory amounts = _amounts(minimum, minimum, minimum, minimum, minimum - 1);

        vm.prank(address(genesisEndpoint));
        vm.expectRevert(BasketVault.BootstrapAssetTooSmall.selector);
        vault.bootstrap(amounts);

        assertEq(metf.totalSupply(), 0);
    }

    function test_BootstrapMintsExactRealSupplyAndVirtualRatiosStayBelowOneTrillionth() public {
        uint256 minimum = vault.MIN_BOOTSTRAP_ASSET();
        uint256[5] memory amounts = _amounts(minimum, minimum * 2, minimum * 3, minimum * 4, minimum * 5);

        vm.prank(address(genesisEndpoint));
        vault.bootstrap(amounts);

        uint256 total = vault.GENESIS_TOTAL_SUPPLY();
        uint256 locked = vault.LOCKED_BOOTSTRAP_SHARES();
        assertEq(total, 1e27);
        assertEq(metf.totalSupply(), total);
        assertEq(metf.balanceOf(address(lockEndpoint)), 1_000_000);
        assertEq(metf.balanceOf(address(genesisEndpoint)), total - locked);
        assertEq(metf.balanceOf(setupAuthority), 0);
        assertEq(metf.balanceOf(guardian), 0);

        for (uint256 i; i < 5; ++i) {
            uint256 actual = coins[i].balanceOf(address(vault));
            assertLe(vault.VIRTUAL_ASSET() * 1e12, actual);
            assertEq(vault.accountedBalance(address(coins[i])), actual);
        }
        assertLe(vault.VIRTUAL_SHARES() * 1e12, metf.totalSupply());
    }

    function test_BootstrapRemainsFailClosedWhenConstituentIsUnqueryable() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);
        coins[2].setBalanceReverts(true);

        vm.prank(address(genesisEndpoint));
        vm.expectRevert(MeasuredTransfer.BalanceQueryFailed.selector);
        vault.bootstrap(amounts);

        coins[2].setBalanceReverts(false);
        assertFalse(vault.bootstrapped());
        assertEq(metf.totalSupply(), 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), 0);
            assertEq(vault.accountedBalance(address(coins[i])), 0);
        }
    }

    function test_BootstrapRejectsVaultCreditAboveGenesisDebit() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);
        coins[0].setCustomPull(true, 5 ether, 10 ether, 0);

        vm.prank(address(genesisEndpoint));
        vm.expectRevert(MeasuredTransfer.InvalidPull.selector);
        vault.bootstrap(amounts);

        assertEq(metf.totalSupply(), 0);
        assertEq(coins[0].balanceOf(address(vault)), 0);
    }

    function test_BootstrapRejectsSenderBalanceIncreaseDuringPull() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);
        coins[0].setCustomPull(true, 0, 10 ether, 1);

        vm.prank(address(genesisEndpoint));
        vm.expectRevert(MeasuredTransfer.InvalidBalanceDirection.selector);
        vault.bootstrap(amounts);

        assertEq(metf.totalSupply(), 0);
    }

    function test_BootstrapNestedCallbackHitsSharedReentrancyGuard() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);
        coins[0].setCallback(address(vault), abi.encodeCall(vault.bootstrap, (amounts)));

        vm.prank(address(genesisEndpoint));
        vault.bootstrap(amounts);

        assertFalse(coins[0].lastCallbackSuccess());
        assertEq(coins[0].lastCallbackError(), bytes4(keccak256("ReentrancyGuardReentrantCall()")));
    }

    function test_BootstrapRevertsWhenLaterLegDonatesEarlierConstituent() public {
        uint256[5] memory amounts = _amounts(10 ether, 20 ether, 30 ether, 40 ether, 50 ether);
        coins[4].setCallback(address(coins[0]), abi.encodeCall(coins[0].mint, (address(vault), 1)));

        vm.prank(address(genesisEndpoint));
        vm.expectRevert();
        vault.bootstrap(amounts);

        assertEq(metf.totalSupply(), 0);
        for (uint256 i; i < 5; ++i) {
            assertEq(coins[i].balanceOf(address(vault)), 0);
        }
    }

    function test_METFIsStandard18DecimalsAndOnlyVaultCanMintOrBurn() public {
        assertEq(metf.decimals(), 18);
        assertEq(metf.vault(), address(vault));

        vm.expectRevert(METF.OnlyVault.selector);
        metf.mint(alice, 1);

        vm.expectRevert(METF.OnlyVault.selector);
        metf.burn(alice, 1);

        vm.expectRevert(METF.InvalidVault.selector);
        new METF("Invalid", "BAD", address(0));
    }

    function _assertGraphConfigurationRejected(GraphCorruption corruption) internal {
        GraphFixture memory graph = _deployGraph(corruption, true);

        vm.prank(setupAuthority);
        vm.expectRevert(BasketVault.InvalidSystemGraph.selector);
        graph.vault.configureSystem(address(graph.metf), graph.genesis, graph.lock);

        assertFalse(graph.vault.configured());
        assertEq(graph.vault.setupAuthority(), setupAuthority);
    }

    function _deployGraph(GraphCorruption corruption, bool matchingCommitment)
        internal
        returns (GraphFixture memory graph)
    {
        uint256 nextNonce = vm.getNonce(address(this));
        address predictedVault = vm.computeCreateAddress(address(this), nextNonce + 5);

        graph.metf = new METF("Graph", "GRPH", predictedVault);
        graph.genesis = address(
            new MockGenesisEndpoint(
                predictedVault, corruption == GraphCorruption.GenesisMetf ? outsider : address(graph.metf)
            )
        );
        graph.positionManager = address(new MockPositionManager());
        address deployedSeed = address(
            new MockSeedEscrowEndpoint(
                corruption == GraphCorruption.SeedVault ? outsider : predictedVault,
                corruption == GraphCorruption.SeedGenesis ? outsider : graph.genesis
            )
        );

        if (corruption == GraphCorruption.CodelessPositionManager) graph.positionManager = outsider;
        if (corruption == GraphCorruption.CodelessSeedEscrow) graph.seedEscrow = outsider;
        else graph.seedEscrow = deployedSeed;
        if (corruption == GraphCorruption.DuplicatePositionAndSeed) graph.positionManager = deployedSeed;
        graph.lock = address(new MockLiquidityLockEndpoint(graph.positionManager, graph.seedEscrow));
        MockSeedEscrowEndpoint(deployedSeed).setLock(corruption == GraphCorruption.SeedLock ? outsider : graph.lock);

        bytes32 commitment = _systemCommitment(
            predictedVault, address(graph.metf), graph.genesis, graph.lock, graph.positionManager, graph.seedEscrow
        );
        if (!matchingCommitment) commitment = bytes32(uint256(commitment) ^ 1);
        graph.vault = new BasketVault(basketTokens, guardian, setupAuthority, commitment);
        assertEq(address(graph.vault), predictedVault);
    }
}
