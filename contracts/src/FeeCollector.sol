// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

/// @title FeeCollector
/// @notice Terminal sink for project fees earned by the finalized Phase-0 sources.
contract FeeCollector {
    enum FeeSourceMode {
        None,
        Payable,
        AccountOnly
    }

    address public immutable recipient;
    address public setupAuthority;

    uint256 public totalProjectFeesReceived;
    uint256 public recordedUnflushedFees;

    mapping(address source => FeeSourceMode mode) private _sourceModes;
    bool private _sourcesConfigured;
    bool private _sourcesFinalized;

    error ZeroAddress();
    error OnlySetupAuthority();
    error DuplicateSource();
    error SourcesAlreadyConfigured();
    error SourcesNotConfigured();
    error SourcesNotFinalized();
    error UnapprovedSource();
    error IncorrectPayment();
    error InsufficientUnrecordedBalance();
    error TransferFailed();

    constructor(address recipient_, address setupAuthority_) {
        if (recipient_ == address(0) || setupAuthority_ == address(0)) revert ZeroAddress();
        recipient = recipient_;
        setupAuthority = setupAuthority_;
    }

    modifier onlySetupAuthority() {
        if (msg.sender != setupAuthority) revert OnlySetupAuthority();
        _;
    }

    /// @notice Returns the immutable accounting mode assigned to `source` during setup.
    function sourceMode(address source) external view returns (FeeSourceMode) {
        return _sourceModes[source];
    }

    /// @notice Returns whether the one-time source set has been configured.
    function sourcesConfigured() external view returns (bool) {
        return _sourcesConfigured;
    }

    /// @notice Returns whether the configured source set is active and setup authority is erased.
    function sourcesFinalized() external view returns (bool) {
        return _sourcesFinalized;
    }

    /// @notice Stores the only three fee sources. Zap and Genesis pay with the call;
    ///         the Hook accounts for native ETH already transferred by PoolManager.
    function configureSources(address zap_, address hook_, address genesis_) external onlySetupAuthority {
        if (_sourcesConfigured) revert SourcesAlreadyConfigured();
        if (zap_ == address(0) || hook_ == address(0) || genesis_ == address(0)) revert ZeroAddress();
        if (zap_ == hook_ || zap_ == genesis_ || hook_ == genesis_) revert DuplicateSource();

        _sourceModes[zap_] = FeeSourceMode.Payable;
        _sourceModes[hook_] = FeeSourceMode.AccountOnly;
        _sourceModes[genesis_] = FeeSourceMode.Payable;
        _sourcesConfigured = true;
    }

    /// @notice Activates the stored sources and permanently destroys setup authority.
    function finalizeSources() external onlySetupAuthority {
        if (!_sourcesConfigured) revert SourcesNotConfigured();

        _sourcesFinalized = true;
        delete setupAuthority;
    }

    /// @notice Records an earned project fee according to the caller's finalized mode.
    function recordProjectFee(uint256 amount) external payable {
        if (!_sourcesFinalized) revert SourcesNotFinalized();

        FeeSourceMode mode = _sourceModes[msg.sender];
        if (mode == FeeSourceMode.None) revert UnapprovedSource();

        if (mode == FeeSourceMode.Payable) {
            if (msg.value != amount) revert IncorrectPayment();
        } else {
            if (msg.value != 0) revert IncorrectPayment();

            uint256 balance = address(this).balance;
            uint256 alreadyRecorded = recordedUnflushedFees;
            if (balance < alreadyRecorded || balance - alreadyRecorded < amount) {
                revert InsufficientUnrecordedBalance();
            }
        }

        recordedUnflushedFees += amount;
        totalProjectFeesReceived += amount;
    }

    /// @notice Sends the complete balance, including unrecorded ETH, to the fixed recipient.
    function flush() external returns (uint256 amount) {
        amount = address(this).balance;
        recordedUnflushedFees = 0;

        (bool success,) = payable(recipient).call{value: amount}("");
        if (!success) revert TransferFailed();
    }

    receive() external payable {}
}
