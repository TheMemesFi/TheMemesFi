// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// @title METF — der Index-Token
/// @notice Ein ERC-20, dessen Angebot ausschließlich vom BasketVault gesteuert wird.
///         Der Token selbst enthält KEINE Logik über Preis, Korb oder Gebühren — er ist
///         nur der Anteilsschein. Alles Wirtschaftliche lebt im Vault.
/// @dev Bewusst minimal: kein Owner-Mint, kein Blacklist, kein Fee-on-Transfer, kein Proxy.
///      Mint/Burn kann NUR der Vault, und der Vault-Adresse wird einmalig im Konstruktor
///      gesetzt und ist unveränderlich. Das ist die rechtlich saubere "kein Manager"-Form.
contract METF is ERC20 {
    /// @notice Der einzige Contract, der minten/brennen darf. Unveränderlich.
    address public immutable vault;

    error OnlyVault();
    error InvalidVault();

    constructor(string memory name_, string memory symbol_, address vault_) ERC20(name_, symbol_) {
        if (vault_ == address(0)) revert InvalidVault();
        vault = vault_;
    }

    modifier onlyVault() {
        if (msg.sender != vault) revert OnlyVault();
        _;
    }

    /// @notice Mintet neue Anteile. Nur der Vault, exakt beim Einzahlen des Korbs.
    function mint(address to, uint256 amount) external onlyVault {
        _mint(to, amount);
    }

    /// @notice Brennt Anteile. Nur der Vault, exakt beim Einlösen gegen den Korb.
    function burn(address from, uint256 amount) external onlyVault {
        _burn(from, amount);
    }
}
