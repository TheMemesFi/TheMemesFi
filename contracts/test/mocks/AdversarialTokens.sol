// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

/// @notice Stateful hostile ERC-20 model. Every hostile branch has an explicit public switch.
contract AdversarialToken {
    enum ReturnStyle {
        True,
        False,
        Empty,
        Malformed,
        Huge,
        GasBurn
    }

    enum BalanceStyle {
        Normal,
        Revert,
        Malformed,
        Huge,
        GasBurn
    }

    string public name;
    string public symbol;
    uint8 public constant decimals = 18;

    mapping(address => uint256) private _balances;
    mapping(address => mapping(address => uint256)) public allowance;
    mapping(address => bool) public senderBlacklisted;
    mapping(address => bool) public receiverBlacklisted;

    ReturnStyle public returnStyle;
    BalanceStyle public balanceStyle;
    bool public paused;
    uint16 public pullDebitBps = 10_000;
    uint16 public pullCreditBps = 10_000;
    uint16 public pushDebitBps = 10_000;
    uint16 public pushCreditBps = 10_000;
    bool public pushMaxEnabled;
    uint256 public pushMaxAmount;
    uint256 public positiveRebaseHits;
    uint256 public negativeRebaseHits;
    uint256 public donationHits;

    address public callbackTarget;
    bytes public callbackData;
    bool public callbackEnabled;
    uint256 public callbackHits;
    bool public lastCallbackSuccess;
    bytes4 public lastCallbackError;
    uint256 public transferHits;
    uint256 public transferFromHits;

    error TokenPaused();
    error SenderBlacklisted();
    error ReceiverBlacklisted();
    error TransferAboveMaximum();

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

    function positiveRebase(address account, uint256 amount) external {
        ++positiveRebaseHits;
        _balances[account] += amount;
    }

    function negativeRebase(address account, uint256 amount) external {
        ++negativeRebaseHits;
        _balances[account] -= amount;
    }

    function donate(address to, uint256 amount) external {
        ++donationHits;
        _balances[msg.sender] -= amount;
        _balances[to] += amount;
    }

    function balanceOf(address account) external view returns (uint256 value) {
        BalanceStyle style = balanceStyle;
        if (style == BalanceStyle.Revert) revert("BALANCE_REVERT");
        if (style == BalanceStyle.GasBurn) {
            assembly {
                for {} 1 {} {}
            }
        }
        value = _balances[account];
        if (style == BalanceStyle.Malformed) {
            assembly ("memory-safe") {
                mstore(0, value)
                return(0, 0x1f)
            }
        }
        if (style == BalanceStyle.Huge) {
            assembly ("memory-safe") {
                mstore(0, value)
                return(0, 0x10000)
            }
        }
    }

    function rawBalanceOf(address account) external view returns (uint256) {
        return _balances[account];
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function setReturnStyle(ReturnStyle style) external {
        returnStyle = style;
    }

    function setBalanceStyle(BalanceStyle style) external {
        balanceStyle = style;
    }

    function setPaused(bool status) external {
        paused = status;
    }

    function setSenderBlacklist(address account, bool status) external {
        senderBlacklisted[account] = status;
    }

    function setReceiverBlacklist(address account, bool status) external {
        receiverBlacklisted[account] = status;
    }

    function setPullBps(uint16 debitBps, uint16 creditBps) external {
        pullDebitBps = debitBps;
        pullCreditBps = creditBps;
    }

    function setPushBps(uint16 debitBps, uint16 creditBps) external {
        pushDebitBps = debitBps;
        pushCreditBps = creditBps;
    }

    function setPushMaximum(bool enabled, uint256 maximum) external {
        pushMaxEnabled = enabled;
        pushMaxAmount = maximum;
    }

    function setCallback(address target, bytes calldata data) external {
        callbackTarget = target;
        callbackData = data;
        callbackEnabled = true;
        lastCallbackSuccess = false;
        lastCallbackError = bytes4(0);
    }

    function clearCallback() external {
        callbackTarget = address(0);
        delete callbackData;
        callbackEnabled = false;
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        ++transferHits;
        _checkLists(msg.sender, to);
        if (pushMaxEnabled && amount > pushMaxAmount) revert TransferAboveMaximum();
        _move(msg.sender, to, amount, pushDebitBps, pushCreditBps);
        _callback();
        return _respond();
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        ++transferFromHits;
        _checkLists(from, to);
        uint256 allowed = allowance[from][msg.sender];
        if (allowed != type(uint256).max) allowance[from][msg.sender] = allowed - amount;
        _move(from, to, amount, pullDebitBps, pullCreditBps);
        _callback();
        return _respond();
    }

    function _checkLists(address from, address to) internal view {
        if (paused) revert TokenPaused();
        if (senderBlacklisted[from]) revert SenderBlacklisted();
        if (receiverBlacklisted[to]) revert ReceiverBlacklisted();
    }

    function _move(address from, address to, uint256 amount, uint16 debitBps, uint16 creditBps) internal {
        uint256 debit = Math.mulDiv(amount, debitBps, 10_000);
        uint256 credit = Math.mulDiv(amount, creditBps, 10_000);
        _balances[from] -= debit;
        _balances[to] += credit;
    }

    function _callback() internal {
        if (!callbackEnabled) return;
        ++callbackHits;
        (bool success, bytes memory result) = callbackTarget.call(callbackData);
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
        if (style == ReturnStyle.Empty) {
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
        if (style == ReturnStyle.GasBurn) {
            assembly {
                for {} 1 {} {}
            }
        }
        return style == ReturnStyle.True;
    }
}

contract AdversarialGenesisEndpoint {
    address public immutable vault;
    address public immutable metf;
    uint8 public state = 4;

    constructor(address vault_, address metf_) {
        vault = vault_;
        metf = metf_;
    }

    function setState(uint8 state_) external {
        state = state_;
    }
}

contract AdversarialPositionManager {}

contract AdversarialSeedEscrowEndpoint {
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

contract AdversarialLiquidityLockEndpoint {
    address public immutable positionManager;
    address public immutable seedEscrow;

    constructor(address positionManager_, address seedEscrow_) {
        positionManager = positionManager_;
        seedEscrow = seedEscrow_;
    }
}
