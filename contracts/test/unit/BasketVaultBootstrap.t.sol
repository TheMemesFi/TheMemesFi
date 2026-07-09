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

    constructor(address vault_, address metf_) {
        vault = vault_;
        metf = metf_;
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
        Malformed
    }

    string public name;
    string public symbol;
    uint8 public constant decimals = 18;

    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    ReturnStyle public returnStyle;
    uint16 public pullFeeBps;
    uint16 public pushFeeBps;
    bool public pushLimitEnabled;
    uint256 public pushDebitLimit;
    uint256 public pushExtraDebit;
    bool public pushReverts;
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
        balanceOf[to] += amount;
    }

    function burn(address from, uint256 amount) external {
        balanceOf[from] -= amount;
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

        uint256 debit = pushLimitEnabled ? Math.min(amount, pushDebitLimit) : amount;
        debit += pushExtraDebit;
        balanceOf[msg.sender] -= debit;
        uint256 credit = debit - Math.mulDiv(debit, pushFeeBps, 10_000);
        balanceOf[to] += credit;
        _callback();
        return _respond();
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) allowance[from][msg.sender] = allowed - amount;

        uint256 debit = customPullEnabled ? customPullDebit : amount;
        uint256 credit = customPullEnabled ? customPullCredit : amount - Math.mulDiv(amount, pullFeeBps, 10_000);
        balanceOf[from] = balanceOf[from] - debit + pullSenderIncrease;
        balanceOf[to] += credit;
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

        vault = new BasketVault(basketTokens, guardian, setupAuthority);
        metf = new METF("Meme ETF", "mETF", address(vault));
        genesisEndpoint = new MockGenesisEndpoint(address(vault), address(metf));
        positionManagerEndpoint = new MockPositionManager();
        seedEscrowEndpoint = new MockSeedEscrowEndpoint(address(vault), address(genesisEndpoint));
        lockEndpoint = new MockLiquidityLockEndpoint(address(positionManagerEndpoint), address(seedEscrowEndpoint));
        seedEscrowEndpoint.setLock(address(lockEndpoint));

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
        new BasketVault(invalid, guardian, setupAuthority);

        invalid = basketTokens;
        invalid[4] = invalid[0];
        vm.expectRevert(BasketVault.DuplicateConstituent.selector);
        new BasketVault(invalid, guardian, setupAuthority);

        invalid = basketTokens;
        invalid[4] = makeAddr("codeLessConstituent");
        vm.expectRevert(BasketVault.InvalidConstituent.selector);
        new BasketVault(invalid, guardian, setupAuthority);
    }

    function test_ConstructorRejectsZeroGuardianAndSetupAuthority() public {
        vm.expectRevert(BasketVault.ZeroAddress.selector);
        new BasketVault(basketTokens, address(0), setupAuthority);

        vm.expectRevert(BasketVault.ZeroAddress.selector);
        new BasketVault(basketTokens, guardian, address(0));
    }

    function test_ConfigureSystemBindsGraphOnceAndDeletesSetupAuthority() public view {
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
    }

    function test_ConfigureSystemRejectsUnauthorizedOrInvalidGraph() public {
        BasketVault fresh = new BasketVault(basketTokens, guardian, setupAuthority);
        METF freshMetf = new METF("Fresh", "FRSH", address(fresh));
        MockGenesisEndpoint genesis = new MockGenesisEndpoint(address(fresh), address(freshMetf));
        MockPositionManager positionManager = new MockPositionManager();
        MockSeedEscrowEndpoint seedEscrow = new MockSeedEscrowEndpoint(address(fresh), address(genesis));
        MockLiquidityLockEndpoint lock = new MockLiquidityLockEndpoint(address(positionManager), address(seedEscrow));
        seedEscrow.setLock(address(lock));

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
        vm.expectRevert(BasketVault.InvalidSystemGraph.selector);
        fresh.configureSystem(address(freshMetf), address(genesis), address(wrongLock));
        vm.stopPrank();
    }

    function test_ConfigureSystemCannotRunTwice() public {
        vm.prank(setupAuthority);
        vm.expectRevert(BasketVault.OnlySetupAuthority.selector);
        vault.configureSystem(address(metf), address(genesisEndpoint), address(lockEndpoint));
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
        }
        assertLe(vault.VIRTUAL_SHARES() * 1e12, metf.totalSupply());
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
}
