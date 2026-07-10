// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

contract ZapMockCode {}

contract ZapMockFeeCollector {
    address public setupAuthority;

    function setSetupAuthority(address authority) external {
        setupAuthority = authority;
    }
}

contract ZapMockVault {
    address[5] private _basket;
    address public metf;
    address public genesisEscrow;
    address public liquiditySeedEscrow;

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
}

contract ZapMockMetf {
    address public immutable vault;

    constructor(address vault_) {
        vault = vault_;
    }
}

contract ZapMockV2Router {
    address public factory;
    address public WETH;

    constructor(address factory_, address weth_) {
        factory = factory_;
        WETH = weth_;
    }

    function setFactory(address factory_) external {
        factory = factory_;
    }

    function setWETH(address weth_) external {
        WETH = weth_;
    }
}

contract ZapMockV3Router {
    address public factory;
    address public WETH9;

    constructor(address factory_, address weth_) {
        factory = factory_;
        WETH9 = weth_;
    }

    function setFactory(address factory_) external {
        factory = factory_;
    }

    function setWETH9(address weth_) external {
        WETH9 = weth_;
    }
}

contract ZapMockV2Factory {
    mapping(address => mapping(address => address)) public getPair;

    function setPair(address tokenA, address tokenB, address pair) external {
        getPair[tokenA][tokenB] = pair;
        getPair[tokenB][tokenA] = pair;
    }
}

contract ZapMockV3Factory {
    mapping(bytes32 => address) private _pools;
    mapping(uint24 => int24) public feeAmountTickSpacing;

    function setPool(address tokenA, address tokenB, uint24 fee, address pool) external {
        _pools[keccak256(abi.encode(tokenA, tokenB, fee))] = pool;
        _pools[keccak256(abi.encode(tokenB, tokenA, fee))] = pool;
        if (feeAmountTickSpacing[fee] == 0) feeAmountTickSpacing[fee] = 1;
    }

    function setFeeAmountTickSpacing(uint24 fee, int24 spacing) external {
        feeAmountTickSpacing[fee] = spacing;
    }

    function getPool(address tokenA, address tokenB, uint24 fee) external view returns (address) {
        return _pools[keccak256(abi.encode(tokenA, tokenB, fee))];
    }
}

contract ZapMockPool {
    address public factory;
    address public token0;
    address public token1;
    uint24 public fee;

    constructor(address factory_, address tokenA, address tokenB, uint24 fee_) {
        factory = factory_;
        (token0, token1) = tokenA < tokenB ? (tokenA, tokenB) : (tokenB, tokenA);
        fee = fee_;
    }

    function setFactory(address factory_) external {
        factory = factory_;
    }

    function setTokens(address tokenA, address tokenB) external {
        token0 = tokenA;
        token1 = tokenB;
    }

    function setFee(uint24 fee_) external {
        fee = fee_;
    }
}
