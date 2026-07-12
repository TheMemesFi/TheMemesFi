// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

interface IDirectBatchPayout {
    function pushBatch(uint256 cycleId, address token, address[] calldata recipients, uint256[] calldata amounts)
        external
        returns (bytes32);
}

contract MockERC20 {
    mapping(address account => uint256 balance) public balanceOf;
    mapping(address owner => mapping(address spender => uint256 amount)) public allowance;
    uint256 public totalSupply;

    function mint(address account, uint256 amount) external {
        balanceOf[account] += amount;
        totalSupply += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    function transfer(address recipient, uint256 amount) external virtual returns (bool) {
        _transfer(msg.sender, recipient, amount);
        return true;
    }

    function transferFrom(address sender, address recipient, uint256 amount) external virtual returns (bool) {
        _spendAllowance(sender, msg.sender, amount);
        _transfer(sender, recipient, amount);
        return true;
    }

    function _spendAllowance(address sender, address spender, uint256 amount) internal {
        uint256 approved = allowance[sender][spender];
        require(approved >= amount, "ALLOWANCE");
        if (approved != type(uint256).max) allowance[sender][spender] = approved - amount;
    }

    function _transfer(address sender, address recipient, uint256 amount) internal virtual {
        require(balanceOf[sender] >= amount, "BALANCE");
        balanceOf[sender] -= amount;
        balanceOf[recipient] += amount;
    }
}

contract FalseReturnToken is MockERC20 {
    function transferFrom(address, address, uint256) external pure override returns (bool) {
        return false;
    }
}

contract RevertingToken is MockERC20 {
    function transferFrom(address, address, uint256) external pure override returns (bool) {
        revert("TOKEN_REVERT");
    }
}

contract MalformedReturnToken is MockERC20 {
    function transferFrom(address sender, address recipient, uint256 amount) external override returns (bool) {
        _spendAllowance(sender, msg.sender, amount);
        _transfer(sender, recipient, amount);
        assembly ("memory-safe") {
            mstore(0, 1)
            return(31, 1)
        }
    }
}

contract NoReturnToken {
    mapping(address account => uint256 balance) public balanceOf;
    mapping(address owner => mapping(address spender => uint256 amount)) public allowance;

    function mint(address account, uint256 amount) external {
        balanceOf[account] += amount;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        return true;
    }

    // Deliberately has no Solidity return value.
    function transferFrom(address sender, address recipient, uint256 amount) external {
        uint256 approved = allowance[sender][msg.sender];
        require(approved >= amount, "ALLOWANCE");
        if (approved != type(uint256).max) allowance[sender][msg.sender] = approved - amount;
        require(balanceOf[sender] >= amount, "BALANCE");
        balanceOf[sender] -= amount;
        balanceOf[recipient] += amount;
    }
}

contract FeeOnTransferToken is MockERC20 {
    uint256 private constant FEE_BPS = 100;

    function _transfer(address sender, address recipient, uint256 amount) internal override {
        require(balanceOf[sender] >= amount, "BALANCE");
        uint256 fee = amount * FEE_BPS / 10_000;
        balanceOf[sender] -= amount;
        balanceOf[recipient] += amount - fee;
        totalSupply -= fee;
    }
}

/// @dev Credits the recipient exactly `amount` while charging an additional fee to the sender.
/// Recipient-only delta checks therefore cannot detect this tax model.
contract SenderFeeToken is MockERC20 {
    uint256 private constant FEE_BPS = 100;

    function _transfer(address sender, address recipient, uint256 amount) internal override {
        uint256 fee = amount * FEE_BPS / 10_000;
        require(balanceOf[sender] >= amount + fee, "BALANCE");
        balanceOf[sender] -= amount + fee;
        balanceOf[recipient] += amount;
        totalSupply -= fee;
    }
}

contract SelectiveRevertToken is MockERC20 {
    address public blockedRecipient;

    function setBlockedRecipient(address account) external {
        blockedRecipient = account;
    }

    function _transfer(address sender, address recipient, uint256 amount) internal override {
        require(recipient != blockedRecipient, "BLOCKED_RECIPIENT");
        super._transfer(sender, recipient, amount);
    }
}

contract ReentrantToken is MockERC20 {
    address public payout;
    bool public callbackAttempted;
    bool public callbackSucceeded;
    bool private _insideCallback;

    function setPayout(address target) external {
        payout = target;
    }

    function transferFrom(address sender, address recipient, uint256 amount) external override returns (bool) {
        if (!_insideCallback) {
            _insideCallback = true;
            callbackAttempted = true;
            address[] memory nestedRecipients = new address[](1);
            nestedRecipients[0] = address(0xBEEF);
            uint256[] memory nestedAmounts = new uint256[](1);
            nestedAmounts[0] = 1;
            (callbackSucceeded,) = payout.call(
                abi.encodeCall(IDirectBatchPayout.pushBatch, (999, address(this), nestedRecipients, nestedAmounts))
            );
            _insideCallback = false;
        }

        _spendAllowance(sender, msg.sender, amount);
        _transfer(sender, recipient, amount);
        return true;
    }
}
