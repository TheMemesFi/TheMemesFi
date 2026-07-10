// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

interface IZapExecutionSurface {
    function INVENTORY_UNIT_SCALE() external view returns (uint256);
    function zapIn(uint256[5] calldata ethSplits, uint256[5] calldata minTokenOut, uint256 minShares, address receiver)
        external
        payable
        returns (uint256 shares);

    function zapOut(uint256 shares, uint256[5] calldata minEthPerLeg, uint256 minTotalEth, address receiver)
        external
        returns (uint256 ethOut);

    function executeGenesisBasket(uint256[5] calldata minTokenOut) external payable returns (uint256[5] memory received);

    function seedMint(
        uint256[5] calldata ethSplits,
        uint256[5] calldata minTokenOut,
        uint256 minShares,
        address receiver
    ) external payable returns (uint256 shares);

    function claimFailedLeg(address token, uint256 units, address receiver, uint256 minNet)
        external
        returns (uint256 debit, uint256 credit);

    function failedSaleUnits(address user, address token) external view returns (uint256 units);
    function totalFailedSaleUnits(address token) external view returns (uint256 units);
    function previewFailedLegClaim(address user, address token, uint256 units)
        external
        view
        returns (bool queryable, uint256 availableUnits, uint256 totalUnits, uint256 payout);
}

contract ZapRejectEthReceiver {
    receive() external payable {
        revert("reject eth");
    }
}

contract ZapExecutionToken is ERC20 {
    mapping(address => bool) public blockedSender;
    mapping(address => bool) public blockedReceiver;
    uint256 public maxTransfer = type(uint256).max;
    address public donationTriggerSender;
    address public donationTriggerReceiver;
    address public donationToken;
    address public donationRecipient;
    uint256 public donationAmount;
    address public feeSender;
    uint16 public senderFeeBps;
    uint256 public balanceGasWaste;

    constructor(string memory name_, string memory symbol_) ERC20(name_, symbol_) {}

    function mint(address to, uint256 amount) external {
        _mint(to, amount);
    }

    function slash(address from, uint256 amount) external {
        _burn(from, amount);
    }

    function setBlockedSender(address account, bool blocked) external {
        blockedSender[account] = blocked;
    }

    function setBlockedReceiver(address account, bool blocked) external {
        blockedReceiver[account] = blocked;
    }

    function setMaxTransfer(uint256 amount) external {
        maxTransfer = amount;
    }

    function setTransferDonation(
        address triggerSender,
        address triggerReceiver,
        address token,
        address recipient,
        uint256 amount
    ) external {
        donationTriggerSender = triggerSender;
        donationTriggerReceiver = triggerReceiver;
        donationToken = token;
        donationRecipient = recipient;
        donationAmount = amount;
    }

    function setSenderFee(address sender, uint16 feeBps) external {
        require(feeBps <= 10_000, "fee");
        feeSender = sender;
        senderFeeBps = feeBps;
    }

    function setBalanceGasWaste(uint256 amount) external {
        balanceGasWaste = amount;
    }

    function balanceOf(address account) public view override returns (uint256) {
        uint256 waste = balanceGasWaste;
        if (waste != 0) {
            uint256 startGas = gasleft();
            while (startGas - gasleft() < waste) {}
        }
        return super.balanceOf(account);
    }

    function _update(address from, address to, uint256 value) internal override {
        if (from != address(0)) require(!blockedSender[from], "blocked sender");
        if (to != address(0)) require(!blockedReceiver[to], "blocked receiver");
        require(value <= maxTransfer, "max transfer");
        if (from == feeSender && to != address(0) && senderFeeBps != 0) {
            uint256 fee = value * senderFeeBps / 10_000;
            super._update(from, address(0), fee);
            super._update(from, to, value - fee);
        } else {
            super._update(from, to, value);
        }
        if (from == donationTriggerSender && to == donationTriggerReceiver && donationAmount != 0) {
            ZapExecutionToken(donationToken).mint(donationRecipient, donationAmount);
        }
    }
}

contract ZapExecutionWETH is ZapExecutionToken {
    constructor() ZapExecutionToken("Wrapped Ether", "WETH") {}

    function deposit() external payable {
        _mint(msg.sender, msg.value);
    }

    function withdraw(uint256 amount) external {
        _burn(msg.sender, amount);
        (bool ok,) = msg.sender.call{value: amount}("");
        require(ok, "withdraw send");
    }

    receive() external payable {}
}

contract ZapExecutionMetf is ERC20 {
    address public immutable vault;

    constructor(address vault_) ERC20("Meme ETF", "mETF") {
        vault = vault_;
    }

    function mint(address to, uint256 amount) external {
        require(msg.sender == vault, "only vault");
        _mint(to, amount);
    }

    function burn(address from, uint256 amount) external {
        require(msg.sender == vault, "only vault");
        _burn(from, amount);
    }
}

contract ZapExecutionVault {
    address[5] private _basket;
    address public metf;
    address public genesisEscrow;
    address public liquiditySeedEscrow;
    uint8 public deferredIndex = type(uint8).max;
    mapping(address => mapping(address => uint256)) public recordedDeferred;

    constructor(address[5] memory basket_) {
        _basket = basket_;
    }

    function configure(address metf_, address genesisEscrow_, address liquiditySeedEscrow_) external {
        metf = metf_;
        genesisEscrow = genesisEscrow_;
        liquiditySeedEscrow = liquiditySeedEscrow_;
    }

    function basket() external view returns (address[5] memory) {
        return _basket;
    }

    function bootstrap(address owner, uint256 shares) external {
        ZapExecutionMetf(metf).mint(owner, shares);
    }

    function setDeferredIndex(uint8 index) external {
        deferredIndex = index;
    }

    function mint(uint256[5] calldata maxAmounts, uint256 minShares, address receiver)
        external
        returns (uint256 shares, uint256[5] memory usedAmounts)
    {
        shares = type(uint256).max;
        for (uint256 i; i < 5; ++i) {
            require(maxAmounts[i] != 0, "zero leg");
            shares = maxAmounts[i] < shares ? maxAmounts[i] : shares;
        }
        require(shares >= minShares, "shares slippage");
        for (uint256 i; i < 5; ++i) {
            IERC20(_basket[i]).transferFrom(msg.sender, address(this), maxAmounts[i]);
            usedAmounts[i] = shares;
            uint256 refund = maxAmounts[i] - shares;
            if (refund != 0) IERC20(_basket[i]).transfer(msg.sender, refund);
        }
        ZapExecutionMetf(metf).mint(receiver, shares);
    }

    function redeem(uint256 shares, uint256[5] calldata minAmounts, address assetReceiver, address claimOwner)
        external
        returns (uint256[5] memory paid, uint256[5] memory deferredUnitsAdded)
    {
        ZapExecutionMetf(metf).burn(msg.sender, shares);
        for (uint256 i; i < 5; ++i) {
            if (i == deferredIndex) {
                recordedDeferred[claimOwner][_basket[i]] += shares;
                deferredUnitsAdded[i] = shares;
                continue;
            }
            IERC20(_basket[i]).transfer(assetReceiver, shares);
            paid[i] = shares;
            require(paid[i] >= minAmounts[i], "redeem slippage");
        }
    }
}

contract ZapExecutionCaller {
    function executeGenesis(address router, uint256[5] calldata minTokenOut)
        external
        payable
        returns (uint256[5] memory received)
    {
        return IZapExecutionSurface(router).executeGenesisBasket{value: msg.value}(minTokenOut);
    }

    function executeSeed(
        address router,
        uint256[5] calldata ethSplits,
        uint256[5] calldata minTokenOut,
        uint256 minShares,
        address receiver
    ) external payable returns (uint256 shares) {
        return IZapExecutionSurface(router).seedMint{value: msg.value}(ethSplits, minTokenOut, minShares, receiver);
    }
}

abstract contract ZapExecutionRouterBase {
    address public factory;
    address internal _weth;
    mapping(address => bool) public failBuy;
    mapping(address => bool) public failSell;
    address public buyDonationTrigger;
    address public buyDonationToken;
    uint256 public buyDonationAmount;
    address public sellDonationTrigger;
    address public sellDonationToken;
    uint256 public sellDonationAmount;

    constructor(address factory_, address weth_) {
        factory = factory_;
        _weth = weth_;
    }

    function setFailBuy(address token, bool status) external {
        failBuy[token] = status;
    }

    function setFailSell(address token, bool status) external {
        failSell[token] = status;
    }

    function setBuyDonation(address triggerToken, address donationToken, uint256 amount) external {
        buyDonationTrigger = triggerToken;
        buyDonationToken = donationToken;
        buyDonationAmount = amount;
    }

    function setSellDonation(address triggerToken, address donationToken, uint256 amount) external {
        sellDonationTrigger = triggerToken;
        sellDonationToken = donationToken;
        sellDonationAmount = amount;
    }

    function _buy(address token, address recipient, uint256 ethIn) internal returns (uint256 out) {
        require(!failBuy[token], "buy failed");
        out = ethIn;
        ZapExecutionToken(token).mint(recipient, out);
        if (token == buyDonationTrigger && buyDonationAmount != 0) {
            ZapExecutionToken(buyDonationToken).mint(recipient, buyDonationAmount);
        }
    }

    function _sell(address token, address recipient, uint256 amountIn) internal returns (uint256 out) {
        require(!failSell[token], "sell failed");
        IERC20(token).transferFrom(msg.sender, address(this), amountIn);
        out = amountIn;
        ZapExecutionWETH(payable(_weth)).deposit{value: out}();
        IERC20(_weth).transfer(recipient, out);
        if (token == sellDonationTrigger && sellDonationAmount != 0) {
            ZapExecutionToken(sellDonationToken).mint(recipient, sellDonationAmount);
        }
    }

    receive() external payable {}
}

contract ZapExecutionV2Router is ZapExecutionRouterBase {
    address public WETH;

    constructor(address factory_, address weth_) ZapExecutionRouterBase(factory_, weth_) {
        WETH = weth_;
    }

    function swapExactETHForTokens(uint256, address[] calldata path, address to, uint256)
        external
        payable
        returns (uint256[] memory amounts)
    {
        uint256 out = _buy(path[path.length - 1], to, msg.value);
        amounts = new uint256[](2);
        amounts[0] = msg.value;
        amounts[1] = out;
    }

    function swapExactTokensForTokens(uint256 amountIn, uint256, address[] calldata path, address to, uint256)
        external
        returns (uint256[] memory amounts)
    {
        uint256 out = _sell(path[0], to, amountIn);
        amounts = new uint256[](2);
        amounts[0] = amountIn;
        amounts[1] = out;
    }
}

contract ZapExecutionV3Router is ZapExecutionRouterBase {
    struct ExactInputSingleParams {
        address tokenIn;
        address tokenOut;
        uint24 fee;
        address recipient;
        uint256 amountIn;
        uint256 amountOutMinimum;
        uint160 sqrtPriceLimitX96;
    }

    address public WETH9;

    constructor(address factory_, address weth_) ZapExecutionRouterBase(factory_, weth_) {
        WETH9 = weth_;
    }

    function exactInputSingle(ExactInputSingleParams calldata params) external payable returns (uint256 out) {
        if (params.tokenIn == WETH9) {
            require(msg.value == params.amountIn, "value");
            out = _buy(params.tokenOut, params.recipient, params.amountIn);
        } else {
            require(msg.value == 0 && params.tokenOut == WETH9, "pair");
            out = _sell(params.tokenIn, params.recipient, params.amountIn);
        }
    }
}
