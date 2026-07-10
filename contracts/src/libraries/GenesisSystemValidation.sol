// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

interface IGenesisValidationVault {
    function basket() external view returns (address[5] memory);
    function systemCommitment() external view returns (bytes32);
    function configured() external view returns (bool);
    function metf() external view returns (address);
    function genesisEscrow() external view returns (address);
    function liquidityLock() external view returns (address);
    function positionManager() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
}

interface IGenesisValidationMetf {
    function vault() external view returns (address);
}

interface IGenesisValidationZap {
    function vault() external view returns (address);
    function metf() external view returns (address);
    function feeCollector() external view returns (address);
    function weth() external view returns (address);
    function genesisEscrow() external view returns (address);
    function liquiditySeedEscrow() external view returns (address);
    function basket() external view returns (address[5] memory);
    function routes(uint256 index) external view returns (uint8 venue, address pool, uint24 fee, bytes32 poolCodehash);
    function computeRouteHash() external view returns (bytes32);
    function routeHash() external view returns (bytes32);
    function routesFinalized() external view returns (bool);
}

interface IGenesisValidationCollector {
    function sourcesFinalized() external view returns (bool);
    function sourceMode(address source) external view returns (uint8);
}

interface IGenesisValidationHook {
    function feeCollector() external view returns (address);
    function metfCurrency() external view returns (address);
}

interface IGenesisValidationSeed {
    function founder() external view returns (address);
    function positionManager() external view returns (address);
    function lock() external view returns (address);
    function seedConfigHash() external view returns (bytes32);
    function requiredFounderNotional() external view returns (uint256);
    function vault() external view returns (address);
    function metf() external view returns (address);
    function zap() external view returns (address);
    function genesisEscrow() external view returns (address);
    function systemConfigured() external view returns (bool);
    function setupAuthority() external view returns (address);
}

interface IGenesisValidationLock {
    function positionManager() external view returns (address);
    function seedEscrow() external view returns (address);
}

/// @notice Tuple passed to Genesis' one-shot graph configuration.
library GenesisSystemValidation {
    bytes32 internal constant EMPTY_CODEHASH = keccak256("");
    bytes32 internal constant SYSTEM_COMMITMENT_TYPEHASH = keccak256(
        "SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
    );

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

    struct RouteSnapshot {
        address weth;
        bytes32 wethCodehash;
        address[5] basket;
        uint8[5] venues;
        address[5] pools;
        bytes32[5] poolCodehashes;
        bool hasV2;
        uint256 requiredFounderNotional;
    }

    struct RuntimeConfig {
        address genesis;
        address founder;
        SystemConfig system;
        address weth;
        bytes32 wethCodehash;
        uint256 requiredFounderNotional;
        uint8[5] venues;
        address[5] pools;
        bytes32[5] poolCodehashes;
    }

    error InvalidSystem();
    error InvalidCodehash();

    function validateConfig(SystemConfig calldata config, address founder, address genesis)
        external
        view
        returns (RouteSnapshot memory snapshot)
    {
        _validateNodes(config);
        if (
            IGenesisValidationMetf(config.metf).vault() != config.vault
                || IGenesisValidationZap(config.zap).vault() != config.vault
                || IGenesisValidationZap(config.zap).metf() != config.metf
                || IGenesisValidationZap(config.zap).feeCollector() != config.feeCollector
                || IGenesisValidationZap(config.zap).genesisEscrow() != genesis
                || IGenesisValidationZap(config.zap).liquiditySeedEscrow() != config.liquiditySeedEscrow
                || IGenesisValidationZap(config.zap).computeRouteHash() != config.routesHash
                || IGenesisValidationSeed(config.liquiditySeedEscrow).founder() != founder
                || IGenesisValidationSeed(config.liquiditySeedEscrow).positionManager() != config.positionManager
                || IGenesisValidationSeed(config.liquiditySeedEscrow).lock() != config.liquidityLock
                || IGenesisValidationSeed(config.liquiditySeedEscrow).seedConfigHash() != config.seedConfigHash
                || IGenesisValidationSeed(config.liquiditySeedEscrow).requiredFounderNotional() == 0
                || IGenesisValidationLock(config.liquidityLock).positionManager() != config.positionManager
                || IGenesisValidationLock(config.liquidityLock).seedEscrow() != config.liquiditySeedEscrow
                || IGenesisValidationHook(config.hook).feeCollector() != config.feeCollector
                || IGenesisValidationHook(config.hook).metfCurrency() != config.metf
        ) revert InvalidSystem();
        if (IGenesisValidationVault(config.vault).systemCommitment() != _vaultCommitment(config, genesis)) {
            revert InvalidSystem();
        }

        snapshot.requiredFounderNotional = IGenesisValidationSeed(config.liquiditySeedEscrow).requiredFounderNotional();
        snapshot.weth = IGenesisValidationZap(config.zap).weth();
        snapshot.wethCodehash = snapshot.weth.codehash;
        _requireCodehash(snapshot.weth, snapshot.wethCodehash);
        snapshot.basket = IGenesisValidationVault(config.vault).basket();
        address[5] memory zapBasket = IGenesisValidationZap(config.zap).basket();
        for (uint256 i; i < 5; ++i) {
            if (
                snapshot.basket[i] == address(0) || snapshot.basket[i].code.length == 0
                    || snapshot.basket[i] != zapBasket[i]
            ) revert InvalidSystem();
            for (uint256 j; j < i; ++j) {
                if (snapshot.basket[i] == snapshot.basket[j]) revert InvalidSystem();
            }
            (uint8 venue, address pool,, bytes32 poolHash) = IGenesisValidationZap(config.zap).routes(i);
            if ((venue != 1 && venue != 2) || pool == address(0) || pool.codehash != poolHash) {
                revert InvalidSystem();
            }
            _validatePoolPair(pool, snapshot.weth, snapshot.basket[i]);
            snapshot.venues[i] = venue;
            snapshot.pools[i] = pool;
            snapshot.poolCodehashes[i] = poolHash;
            if (venue == 1) snapshot.hasV2 = true;
        }
    }

    function validateReady(RuntimeConfig calldata runtime) external view {
        SystemConfig calldata config = runtime.system;
        _validateNodes(config);
        _requireCodehash(runtime.weth, runtime.wethCodehash);
        if (
            !IGenesisValidationVault(config.vault).configured()
                || IGenesisValidationVault(config.vault).metf() != config.metf
                || IGenesisValidationVault(config.vault).genesisEscrow() != runtime.genesis
                || IGenesisValidationVault(config.vault).liquidityLock() != config.liquidityLock
                || IGenesisValidationVault(config.vault).positionManager() != config.positionManager
                || IGenesisValidationVault(config.vault).liquiditySeedEscrow() != config.liquiditySeedEscrow
                || IGenesisValidationSeed(config.liquiditySeedEscrow).vault() != config.vault
                || IGenesisValidationSeed(config.liquiditySeedEscrow).metf() != config.metf
                || IGenesisValidationSeed(config.liquiditySeedEscrow).zap() != config.zap
                || IGenesisValidationSeed(config.liquiditySeedEscrow).genesisEscrow() != runtime.genesis
                || !IGenesisValidationSeed(config.liquiditySeedEscrow).systemConfigured()
                || IGenesisValidationSeed(config.liquiditySeedEscrow).setupAuthority() != address(0)
                || IGenesisValidationSeed(config.liquiditySeedEscrow).founder() != runtime.founder
                || IGenesisValidationSeed(config.liquiditySeedEscrow).positionManager() != config.positionManager
                || IGenesisValidationSeed(config.liquiditySeedEscrow).lock() != config.liquidityLock
                || IGenesisValidationSeed(config.liquiditySeedEscrow).seedConfigHash() != config.seedConfigHash
                || IGenesisValidationSeed(config.liquiditySeedEscrow).requiredFounderNotional()
                    != runtime.requiredFounderNotional || IGenesisValidationMetf(config.metf).vault() != config.vault
                || IGenesisValidationZap(config.zap).vault() != config.vault
                || IGenesisValidationZap(config.zap).metf() != config.metf
                || IGenesisValidationZap(config.zap).feeCollector() != config.feeCollector
                || IGenesisValidationZap(config.zap).genesisEscrow() != runtime.genesis
                || IGenesisValidationZap(config.zap).liquiditySeedEscrow() != config.liquiditySeedEscrow
                || IGenesisValidationZap(config.zap).computeRouteHash() != config.routesHash
                || IGenesisValidationLock(config.liquidityLock).positionManager() != config.positionManager
                || IGenesisValidationLock(config.liquidityLock).seedEscrow() != config.liquiditySeedEscrow
                || IGenesisValidationHook(config.hook).feeCollector() != config.feeCollector
                || IGenesisValidationHook(config.hook).metfCurrency() != config.metf
                || !IGenesisValidationZap(config.zap).routesFinalized()
                || IGenesisValidationZap(config.zap).routeHash() != config.routesHash
                || IGenesisValidationZap(config.zap).weth() != runtime.weth
                || !IGenesisValidationCollector(config.feeCollector).sourcesFinalized()
                || IGenesisValidationCollector(config.feeCollector).sourceMode(config.zap) != 1
                || IGenesisValidationCollector(config.feeCollector).sourceMode(runtime.genesis) != 1
                || IGenesisValidationCollector(config.feeCollector).sourceMode(config.hook) != 2
                || IGenesisValidationVault(config.vault).systemCommitment() != _vaultCommitment(config, runtime.genesis)
        ) revert InvalidSystem();
        for (uint256 i; i < 5; ++i) {
            (uint8 venue, address pool,, bytes32 poolHash) = IGenesisValidationZap(config.zap).routes(i);
            if (
                venue != runtime.venues[i] || pool != runtime.pools[i] || poolHash != runtime.poolCodehashes[i]
                    || pool.codehash != poolHash
            ) revert InvalidSystem();
        }
    }

    function _validateNodes(SystemConfig calldata config) private view {
        address[8] memory nodes = [
            config.vault,
            config.metf,
            config.zap,
            config.feeCollector,
            config.hook,
            config.liquiditySeedEscrow,
            config.liquidityLock,
            config.positionManager
        ];
        bytes32[8] memory hashes = [
            config.vaultCodehash,
            config.metfCodehash,
            config.zapCodehash,
            config.feeCollectorCodehash,
            config.hookCodehash,
            config.liquiditySeedEscrowCodehash,
            config.liquidityLockCodehash,
            config.positionManagerCodehash
        ];
        if (config.routesHash == bytes32(0) || config.seedConfigHash == bytes32(0)) revert InvalidSystem();
        for (uint256 i; i < 8; ++i) {
            _requireCodehash(nodes[i], hashes[i]);
            for (uint256 j; j < i; ++j) {
                if (nodes[i] == nodes[j]) revert InvalidSystem();
            }
        }
    }

    function _vaultCommitment(SystemConfig calldata config, address genesis) private view returns (bytes32) {
        return keccak256(
            abi.encode(
                SYSTEM_COMMITMENT_TYPEHASH,
                block.chainid,
                config.vault,
                config.metf,
                config.metfCodehash,
                genesis,
                genesis.codehash,
                config.liquidityLock,
                config.liquidityLockCodehash,
                config.positionManager,
                config.positionManagerCodehash,
                config.liquiditySeedEscrow,
                config.liquiditySeedEscrowCodehash
            )
        );
    }

    function _validatePoolPair(address pool, address tokenA, address tokenB) private view {
        address token0 = _readAddress(pool, bytes4(keccak256("token0()")));
        address token1 = _readAddress(pool, bytes4(keccak256("token1()")));
        if (!((token0 == tokenA && token1 == tokenB) || (token0 == tokenB && token1 == tokenA))) {
            revert InvalidSystem();
        }
    }

    function _readAddress(address target, bytes4 selector) private view returns (address value) {
        (bool ok, bytes memory data) = target.staticcall(abi.encodeWithSelector(selector));
        if (!ok || data.length != 32) revert InvalidSystem();
        value = abi.decode(data, (address));
        if (value == address(0)) revert InvalidSystem();
    }

    function _requireCodehash(address target, bytes32 expected) private view {
        if (
            target == address(0) || expected == bytes32(0) || expected == EMPTY_CODEHASH || target.code.length == 0
                || target.codehash != expected
        ) revert InvalidCodehash();
    }
}
