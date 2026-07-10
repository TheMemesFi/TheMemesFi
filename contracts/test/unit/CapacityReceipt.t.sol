// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Test} from "forge-std/Test.sol";
import {CapacityReceipt} from "../../src/libraries/CapacityReceipt.sol";

contract CapacityReceiptHarness {
    mapping(uint256 nonce => bool used) public nonceUsed;
    uint256 public authenticationSuccesses;

    function hashCapacityReceipt(CapacityReceipt.CapacityReceiptData calldata data) external pure returns (bytes32) {
        return CapacityReceipt.hashCapacityReceipt(data);
    }

    function domainSeparator(uint256 chainId, address genesis) external pure returns (bytes32) {
        return CapacityReceipt.domainSeparator(chainId, genesis);
    }

    function digest(CapacityReceipt.CapacityReceiptData calldata data) external pure returns (bytes32) {
        return CapacityReceipt.digest(data);
    }

    function authenticate(
        CapacityReceipt.CapacityReceiptData calldata data,
        bytes calldata signature,
        CapacityReceipt.StaticRules calldata rules
    ) external returns (bytes32 authenticatedDigest) {
        authenticatedDigest = CapacityReceipt.authenticate(data, signature, rules, nonceUsed[data.nonce]);
        ++authenticationSuccesses;
    }

    function validateAndConsume(
        CapacityReceipt.CapacityReceiptData calldata data,
        bytes calldata signature,
        CapacityReceipt.ValidationRules calldata rules
    ) external returns (bytes32 validatedDigest) {
        validatedDigest = CapacityReceipt.validate(data, signature, rules, nonceUsed[data.nonce]);
        nonceUsed[data.nonce] = true;
    }
}

contract CapacityReceiptTest is Test {
    uint256 internal constant SIGNER_KEY = 0xA11CE;
    uint256 internal constant OTHER_KEY = 0xB0B;
    uint256 internal constant CHAIN_ID = 46_630;
    uint256 internal constant NOW = 1_800_000_000;
    uint256 internal constant BLOCK_NUMBER = 12_345_678;
    uint256 internal constant MIN_RAISE = 10 ether;
    uint256 internal constant MAX_RAISE = 100 ether;
    bytes32 internal constant ROUTES_HASH = keccak256("five-final-routes");
    bytes32 internal constant SEED_CONFIG_HASH = keccak256("final-seed-config");

    CapacityReceiptHarness internal harness;
    address internal signer;

    function setUp() public {
        vm.chainId(CHAIN_ID);
        vm.warp(NOW);
        vm.roll(BLOCK_NUMBER);
        signer = vm.addr(SIGNER_KEY);
        harness = new CapacityReceiptHarness();
    }

    function test_hashCapacityReceiptMatchesExactTenFieldType() public view {
        CapacityReceipt.CapacityReceiptData memory data = _validData(17);
        bytes32 expectedTypehash = keccak256(
            "CapacityReceiptData(uint256 chainId,address genesis,bytes32 routesHash,bytes32 seedConfigHash,uint256 snapshotBlock,uint256 snapshotTimestamp,uint256 cap,uint256 founderNotional,uint256 expiresAt,uint256 nonce)"
        );
        bytes32 expected = keccak256(
            abi.encode(
                expectedTypehash,
                data.chainId,
                data.genesis,
                data.routesHash,
                data.seedConfigHash,
                data.snapshotBlock,
                data.snapshotTimestamp,
                data.cap,
                data.founderNotional,
                data.expiresAt,
                data.nonce
            )
        );

        assertEq(harness.hashCapacityReceipt(data), expected);
    }

    function test_everyReceiptFieldChangesTheStructHash() public view {
        CapacityReceipt.CapacityReceiptData memory original = _validData(17);
        bytes32 expected = harness.hashCapacityReceipt(original);
        CapacityReceipt.CapacityReceiptData memory changed = original;

        changed.chainId += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "chainId");
        changed = original;
        changed.genesis = address(0xBEEF);
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "genesis");
        changed = original;
        changed.routesHash = bytes32(uint256(1));
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "routesHash");
        changed = original;
        changed.seedConfigHash = bytes32(uint256(1));
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "seedConfigHash");
        changed = original;
        changed.snapshotBlock += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "snapshotBlock");
        changed = original;
        changed.snapshotTimestamp += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "snapshotTimestamp");
        changed = original;
        changed.cap += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "cap");
        changed = original;
        changed.founderNotional += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "founderNotional");
        changed = original;
        changed.expiresAt += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "expiresAt");
        changed = original;
        changed.nonce += 1;
        assertNotEq(harness.hashCapacityReceipt(changed), expected, "nonce");
    }

    function test_domainSeparatorUsesFixedNameVersionChainAndGenesis() public view {
        bytes32 expected = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("mETF Capacity Receipt"),
                keccak256("1"),
                CHAIN_ID,
                address(harness)
            )
        );

        assertEq(harness.domainSeparator(CHAIN_ID, address(harness)), expected);
    }

    function test_validReceiptReturnsDigestAndConsumesArbitraryUnusedNonce() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(999);
        CapacityReceipt.ValidationRules memory rules = _rules();
        bytes memory signature = _sign(data, SIGNER_KEY);

        bytes32 result = harness.validateAndConsume(data, signature, rules);

        assertEq(result, harness.digest(data));
        assertTrue(harness.nonceUsed(999));
    }

    function test_authenticateRejectsInvalidSignatureBeforeSuccessAndNeverConsumesNonce() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(28);
        bytes memory invalidSignature = _sign(data, OTHER_KEY);

        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.authenticate(data, invalidSignature, _staticRules());
        assertEq(harness.authenticationSuccesses(), 0);
        assertFalse(harness.nonceUsed(data.nonce));

        CapacityReceipt.ValidationRules memory liveInvalidRules = _rules();
        liveInvalidRules.totalCommitted = data.cap + 1;
        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.validateAndConsume(data, invalidSignature, liveInvalidRules);
        assertEq(harness.authenticationSuccesses(), 0, "live failure cannot mask bad signature");
        assertFalse(harness.nonceUsed(data.nonce));

        bytes memory validSignature = _sign(data, SIGNER_KEY);
        assertEq(harness.authenticate(data, validSignature, _staticRules()), harness.digest(data));
        assertEq(harness.authenticate(data, validSignature, _staticRules()), harness.digest(data));
        assertEq(harness.authenticationSuccesses(), 2);
        assertFalse(harness.nonceUsed(data.nonce), "authentication cannot own caller nonce state");
    }

    function test_authenticReceiptPassesAuthenticationBeforeLiveCapOrPrefundFailure() public {
        CapacityReceipt.CapacityReceiptData memory capData = _validData(29);
        bytes memory capSignature = _sign(capData, SIGNER_KEY);
        CapacityReceipt.ValidationRules memory capRules = _rules();
        capRules.totalCommitted = capData.cap + 1;

        assertEq(harness.authenticate(capData, capSignature, _staticRules()), harness.digest(capData));
        vm.expectRevert(CapacityReceipt.CommittedAboveCap.selector);
        harness.validateAndConsume(capData, capSignature, capRules);
        assertFalse(harness.nonceUsed(capData.nonce));

        CapacityReceipt.CapacityReceiptData memory prefundData = _validData(30);
        bytes memory prefundSignature = _sign(prefundData, SIGNER_KEY);
        CapacityReceipt.ValidationRules memory prefundRules = _rules();
        prefundRules.founderPrefunded = prefundData.founderNotional - 1;

        assertEq(harness.authenticate(prefundData, prefundSignature, _staticRules()), harness.digest(prefundData));
        vm.expectRevert(CapacityReceipt.FounderNotFullyPrefunded.selector);
        harness.validateAndConsume(prefundData, prefundSignature, prefundRules);
        assertFalse(harness.nonceUsed(prefundData.nonce));
    }

    function test_rejectsWrongChainEvenWhenExpectedSignerSignedIt() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(1);
        data.chainId = CHAIN_ID + 1;

        _expectValidationRevert(CapacityReceipt.WrongChain.selector, data, SIGNER_KEY, _rules());
    }

    function test_rejectsWrongGenesisEvenWhenExpectedSignerSignedIt() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(2);
        data.genesis = address(0xBEEF);

        _expectValidationRevert(CapacityReceipt.WrongGenesis.selector, data, SIGNER_KEY, _rules());
    }

    function test_rejectsWrongRoutesHashEvenWhenExpectedSignerSignedIt() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(3);
        data.routesHash = bytes32(uint256(1));

        _expectValidationRevert(CapacityReceipt.WrongRoutesHash.selector, data, SIGNER_KEY, _rules());
    }

    function test_rejectsWrongSeedConfigHashEvenWhenExpectedSignerSignedIt() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(31);
        data.seedConfigHash = keccak256("different-seed-config");
        bytes memory signature = _sign(data, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.WrongSeedConfigHash.selector);
        harness.authenticate(data, signature, _staticRules());
    }

    function test_rejectsWrongFounderNotionalEvenWhenExpectedSignerSignedIt() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(32);
        data.founderNotional += 1;
        bytes memory signature = _sign(data, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.WrongFounderNotional.selector);
        harness.authenticate(data, signature, _staticRules());
    }

    function test_rejectsSignatureFromWrongSigner() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(4);

        _expectValidationRevert(CapacityReceipt.InvalidSignature.selector, data, OTHER_KEY, _rules());
    }

    function test_rejectsSignatureMadeForWrongDomainVersion() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(5);
        bytes32 wrongDomain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("mETF Capacity Receipt"),
                keccak256("2"),
                CHAIN_ID,
                address(harness)
            )
        );
        bytes32 wrongDigest = keccak256(abi.encodePacked("\x19\x01", wrongDomain, harness.hashCapacityReceipt(data)));

        bytes memory signature = _signDigest(wrongDigest, SIGNER_KEY);
        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.validateAndConsume(data, signature, _rules());
    }

    function test_rejectsLegacyNineFieldSignature() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(35);
        bytes32 legacyTypehash = keccak256(
            "CapacityReceiptData(uint256 chainId,address genesis,bytes32 routesHash,uint256 snapshotBlock,uint256 snapshotTimestamp,uint256 cap,uint256 founderNotional,uint256 expiresAt,uint256 nonce)"
        );
        bytes32 legacyStructHash = keccak256(
            abi.encode(
                legacyTypehash,
                data.chainId,
                data.genesis,
                data.routesHash,
                data.snapshotBlock,
                data.snapshotTimestamp,
                data.cap,
                data.founderNotional,
                data.expiresAt,
                data.nonce
            )
        );
        bytes32 legacyDigest = keccak256(
            abi.encodePacked("\x19\x01", harness.domainSeparator(data.chainId, data.genesis), legacyStructHash)
        );
        bytes memory legacySignature = _signDigest(legacyDigest, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.validateAndConsume(data, legacySignature, _rules());
    }

    function test_rejectsMalformedSignatureWithoutConsumingNonce() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(6);

        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.validateAndConsume(data, hex"1234", _rules());
        assertFalse(harness.nonceUsed(data.nonce));

        harness.validateAndConsume(data, _sign(data, SIGNER_KEY), _rules());
        assertTrue(harness.nonceUsed(data.nonce));
    }

    function test_acceptsOnlyCanonicalSixtyFiveByteLowSSignatures() public {
        CapacityReceipt.CapacityReceiptData memory compactData = _validData(20);
        bytes32 compactDigest = harness.digest(compactData);
        (uint8 compactV, bytes32 compactR, bytes32 compactS) = vm.sign(SIGNER_KEY, compactDigest);
        bytes32 vs = compactS | bytes32(uint256(compactV - 27) << 255);

        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.validateAndConsume(compactData, abi.encodePacked(compactR, vs), _rules());

        CapacityReceipt.CapacityReceiptData memory highSData = _validData(21);
        bytes32 highSDigest = harness.digest(highSData);
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(SIGNER_KEY, highSDigest);
        uint256 curveOrder = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141;
        bytes32 highS = bytes32(curveOrder - uint256(s));
        uint8 flippedV = v == 27 ? 28 : 27;

        vm.expectRevert(CapacityReceipt.InvalidSignature.selector);
        harness.validateAndConsume(highSData, abi.encodePacked(r, highS, flippedV), _rules());
    }

    function test_rejectsUsedNonce() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(7);
        bytes memory signature = _sign(data, SIGNER_KEY);
        CapacityReceipt.ValidationRules memory rules = _rules();
        harness.validateAndConsume(data, signature, rules);

        vm.expectRevert(CapacityReceipt.NonceAlreadyUsed.selector);
        harness.validateAndConsume(data, signature, rules);
    }

    function test_rejectsZeroOrFutureSnapshotBlock() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(8);
        data.snapshotBlock = 0;
        _expectValidationRevert(CapacityReceipt.InvalidSnapshotBlock.selector, data, SIGNER_KEY, _rules());

        data = _validData(9);
        data.snapshotBlock = block.number + 1;
        _expectValidationRevert(CapacityReceipt.SnapshotBlockInFuture.selector, data, SIGNER_KEY, _rules());
    }

    function test_rejectsFutureSnapshotTimestamp() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(10);
        data.snapshotTimestamp = block.timestamp + 1;

        _expectValidationRevert(CapacityReceipt.SnapshotTimestampInFuture.selector, data, SIGNER_KEY, _rules());
    }

    function test_snapshotExactlyOneHourOldIsValidButOneSecondOlderIsStale() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(11);
        data.snapshotTimestamp = block.timestamp - 1 hours;
        data.expiresAt = block.timestamp;
        harness.validateAndConsume(data, _sign(data, SIGNER_KEY), _rules());

        data = _validData(12);
        data.snapshotTimestamp = block.timestamp - 1 hours - 1;
        _expectValidationRevert(CapacityReceipt.SnapshotTooOld.selector, data, SIGNER_KEY, _rules());
    }

    function test_receiptIsValidAtExpiryAndRejectedOneSecondAfter() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(13);
        data.expiresAt = block.timestamp;
        harness.validateAndConsume(data, _sign(data, SIGNER_KEY), _rules());

        data = _validData(14);
        data.expiresAt = block.timestamp - 1;
        _expectValidationRevert(CapacityReceipt.ReceiptExpired.selector, data, SIGNER_KEY, _rules());
    }

    function test_expiryCannotExtendReceiptBeyondOneHourFromSnapshot() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(22);
        data.expiresAt = data.snapshotTimestamp + 1 hours + 1;

        _expectValidationRevert(CapacityReceipt.ExpiryBeyondFreshness.selector, data, SIGNER_KEY, _rules());

        data = _validData(23);
        data.expiresAt = data.snapshotTimestamp + 1 hours;
        harness.validateAndConsume(data, _sign(data, SIGNER_KEY), _rules());
    }

    function test_rejectsCapBelowMinimumOrAboveImmutableMaximum() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(15);
        data.cap = MIN_RAISE - 1;
        _expectValidationRevert(CapacityReceipt.CapBelowMinimum.selector, data, SIGNER_KEY, _rules());

        data = _validData(16);
        data.cap = MAX_RAISE + 1;
        _expectValidationRevert(CapacityReceipt.CapAboveMaximum.selector, data, SIGNER_KEY, _rules());
    }

    function test_rejectsCommittedEthAboveSignedCap() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(17);
        CapacityReceipt.ValidationRules memory rules = _rules();
        rules.totalCommitted = data.cap + 1;

        _expectValidationRevert(CapacityReceipt.CommittedAboveCap.selector, data, SIGNER_KEY, rules);
    }

    function test_rejectsFounderNotionalThatIsNotFullyPrefunded() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(18);
        CapacityReceipt.ValidationRules memory rules = _rules();
        rules.founderPrefunded = data.founderNotional - 1;

        _expectValidationRevert(CapacityReceipt.FounderNotFullyPrefunded.selector, data, SIGNER_KEY, rules);
    }

    function test_rejectsZeroExpectedSigner() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(19);
        CapacityReceipt.ValidationRules memory rules = _rules();
        rules.expectedSigner = address(0);

        _expectValidationRevert(CapacityReceipt.InvalidExpectedSigner.selector, data, SIGNER_KEY, rules);
    }

    function test_rejectsZeroExpectedSeedConfigHash() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(33);
        CapacityReceipt.StaticRules memory rules = _staticRules();
        rules.expectedSeedConfigHash = bytes32(0);
        bytes memory signature = _sign(data, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.InvalidExpectedSeedConfigHash.selector);
        harness.authenticate(data, signature, rules);
    }

    function test_rejectsZeroExpectedFounderNotional() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(34);
        CapacityReceipt.StaticRules memory rules = _staticRules();
        rules.expectedFounderNotional = 0;
        bytes memory signature = _sign(data, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.InvalidExpectedFounderNotional.selector);
        harness.authenticate(data, signature, rules);
    }

    function test_validateForwardsExpectedSeedAndFounderRules() public {
        CapacityReceipt.CapacityReceiptData memory seedData = _validData(36);
        CapacityReceipt.ValidationRules memory seedRules = _rules();
        seedRules.expectedSeedConfigHash = keccak256("other-expected-seed");
        _expectValidationRevert(CapacityReceipt.WrongSeedConfigHash.selector, seedData, SIGNER_KEY, seedRules);

        CapacityReceipt.CapacityReceiptData memory founderData = _validData(37);
        CapacityReceipt.ValidationRules memory founderRules = _rules();
        founderRules.expectedFounderNotional += 1;
        _expectValidationRevert(CapacityReceipt.WrongFounderNotional.selector, founderData, SIGNER_KEY, founderRules);
    }

    function testFuzz_expectedSeedConfigCannotBeReplacedByAnAuthenticallySignedValue(bytes32 replacement) public {
        if (replacement == SEED_CONFIG_HASH) replacement = bytes32(uint256(replacement) ^ 1);
        CapacityReceipt.CapacityReceiptData memory data = _validData(38);
        data.seedConfigHash = replacement;
        bytes memory signature = _sign(data, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.WrongSeedConfigHash.selector);
        harness.authenticate(data, signature, _staticRules());
    }

    function testFuzz_expectedFounderNotionalCannotBeReplacedByAnAuthenticallySignedValue(uint256 replacement) public {
        if (replacement == 0 || replacement == 25 ether) replacement = 25 ether + 1;
        CapacityReceipt.CapacityReceiptData memory data = _validData(39);
        data.founderNotional = replacement;
        bytes memory signature = _sign(data, SIGNER_KEY);

        vm.expectRevert(CapacityReceipt.WrongFounderNotional.selector);
        harness.authenticate(data, signature, _staticRules());
    }

    function test_rejectsInvalidValidationDomainAndZeroFounderNotional() public {
        CapacityReceipt.CapacityReceiptData memory data = _validData(24);
        CapacityReceipt.ValidationRules memory rules = _rules();
        rules.expectedGenesis = address(0);
        _expectValidationRevert(CapacityReceipt.InvalidExpectedGenesis.selector, data, SIGNER_KEY, rules);

        data = _validData(25);
        rules = _rules();
        rules.expectedRoutesHash = bytes32(0);
        _expectValidationRevert(CapacityReceipt.InvalidExpectedRoutesHash.selector, data, SIGNER_KEY, rules);

        data = _validData(26);
        rules = _rules();
        rules.minRaise = MAX_RAISE + 1;
        _expectValidationRevert(CapacityReceipt.InvalidRaiseBounds.selector, data, SIGNER_KEY, rules);

        data = _validData(27);
        data.founderNotional = 0;
        _expectValidationRevert(CapacityReceipt.InvalidFounderNotional.selector, data, SIGNER_KEY, _rules());
    }

    function _validData(uint256 nonce) internal view returns (CapacityReceipt.CapacityReceiptData memory data) {
        data = CapacityReceipt.CapacityReceiptData({
            chainId: CHAIN_ID,
            genesis: address(harness),
            routesHash: ROUTES_HASH,
            seedConfigHash: SEED_CONFIG_HASH,
            snapshotBlock: block.number,
            snapshotTimestamp: block.timestamp - 30 minutes,
            cap: 80 ether,
            founderNotional: 25 ether,
            expiresAt: block.timestamp + 30 minutes,
            nonce: nonce
        });
    }

    function _rules() internal view returns (CapacityReceipt.ValidationRules memory rules) {
        rules = CapacityReceipt.ValidationRules({
            expectedGenesis: address(harness),
            expectedRoutesHash: ROUTES_HASH,
            expectedSeedConfigHash: SEED_CONFIG_HASH,
            expectedFounderNotional: 25 ether,
            expectedSigner: signer,
            minRaise: MIN_RAISE,
            maxRaise: MAX_RAISE,
            totalCommitted: 50 ether,
            founderPrefunded: 25 ether
        });
    }

    function _staticRules() internal view returns (CapacityReceipt.StaticRules memory rules) {
        rules = CapacityReceipt.StaticRules({
            expectedGenesis: address(harness),
            expectedRoutesHash: ROUTES_HASH,
            expectedSeedConfigHash: SEED_CONFIG_HASH,
            expectedFounderNotional: 25 ether,
            expectedSigner: signer,
            minRaise: MIN_RAISE,
            maxRaise: MAX_RAISE
        });
    }

    function _sign(CapacityReceipt.CapacityReceiptData memory data, uint256 privateKey)
        internal
        view
        returns (bytes memory)
    {
        return _signDigest(harness.digest(data), privateKey);
    }

    function _expectValidationRevert(
        bytes4 selector,
        CapacityReceipt.CapacityReceiptData memory data,
        uint256 privateKey,
        CapacityReceipt.ValidationRules memory rules
    ) internal {
        bytes memory signature = _sign(data, privateKey);
        vm.expectRevert(selector);
        harness.validateAndConsume(data, signature, rules);
    }

    function _signDigest(bytes32 signedDigest, uint256 privateKey) internal pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(privateKey, signedDigest);
        return abi.encodePacked(r, s, v);
    }
}
