# mETF Phase 0 Launch Readiness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** Build and prove the Founder-approved, non-upgradeable Phase-0 mETF system through a complete Robinhood testnet launch rehearsal, stopping before any Founder-signed Mainnet transaction or use of real funds.

**Architecture:** Eight production contracts form a closed trust graph: METF, BasketVault, ZapRouter, FeeCollector, FeeHook, GenesisEscrow, LiquiditySeedEscrow and LiquidityLock. One-time setup functions solve constructor-address cycles and permanently erase setup authority; after finalization only the bounded Guardian and non-custodial Keeper capabilities remain. A deterministic deployment manifest feeds the website, scanner, capacity engine, watchdog, release verifier and evidence package.

**Tech Stack:** Solidity 0.8.26, Foundry 1.7.1, OpenZeppelin 5, Uniswap v4 core/periphery/hooks, Python 3.13.12 CI with Python 3.9+ standard-library compatibility, Node 24.18.0 and npm 11.16.0, React 19.2.7, TypeScript 7.0.2, Vite 8.1.4, viem 2.55.0, Vitest 4.1.10 and Playwright 1.61.1.

## Global Constraints

- Exactly five immutable Phase-0 constituent addresses: CASHCAT, DIH, ARROW, MARIAN and 4663.
- Genesis begins near 5 x 20 percent by net ETH spend; no rotation, replacement, rebalancing or NAV-dependent behavior.
- METF transfers and direct in-kind vault use are fee-free.
- Official Zap and canonical v4 pool charge at most 100 bps project fee; canonical LP fee is static 3000 pips (0.30 percent), tick spacing 60.
- Hook supports exact-input only, rejects every non-canonical pool key and can only reduce the project fee irreversibly.
- No proxy, upgrade, arbitrary call, custody admin path, multisig assumption, external-audit claim or normal-transfer tax.
- Guardian powers are exactly those in the approved spec; max redeem pause 24 hours followed by at least seven open days.
- Genesis real supply is exactly 1,000,000,000 x 1e18, with exactly 1,000,000 base units plus distribution dust locked.
- Quote validity is the earlier of 15 seconds or 200 blocks.
- Security fuzzing runs at least 10,000 cases; invariants run at least 500 runs at depth 128 and reject vacant traces.
- Mainnet broadcasts, real-money transfers, DNS changes and irreversible external actions require a separate Founder go and are excluded here.

---

## File map

### Production contracts

- contracts/src/METF.sol: minimal vault-only ERC-20.
- contracts/src/BasketVault.sol: fixed-basket accounting, bootstrap, mint, redeem, deferred claims and Guardian controls.
- contracts/src/FeeCollector.sol: immutable fee recipient, finalized source set, monotonic earned counter and permissionless flush.
- contracts/src/ZapRouter.sol: immutable v2/v3 infrastructure, finalized five routes, Zap fees, Genesis basket execution and per-leg Zap-out claims.
- contracts/src/FeeHook.sol: canonical v4 key enforcement and ETH-side project-fee deltas.
- contracts/src/GenesisEscrow.sol: eight-state launch machine, participant accounting, receipt verification, TWAP references, tranche commit/reveal, refund and recovery.
- contracts/src/LiquidityLock.sol: terminal ERC-721 receiver bound to the PositionManager and its creating LiquiditySeedEscrow, with no withdrawal or approval surface.
- contracts/src/LiquiditySeedEscrow.sol: Founder-only prefunding, atomic proportional mint, full-range v4 LP mint, NFT lock and Genesis finalization.
- contracts/src/interfaces/*.sol: narrow cross-contract and venue interfaces.
- contracts/src/libraries/MeasuredTransfer.sol: low-level ERC-20 calls plus source/destination balance-delta accounting.
- contracts/src/libraries/CapacityReceipt.sol: EIP-712 receipt struct and hashing.
- contracts/src/libraries/RouteTypes.sol: canonical v2/v3 route representation and route hash.

### Verification and deployment

- contracts/test/unit/*.t.sol: per-contract unit tests.
- contracts/test/fuzz/*.t.sol: 10,000-case security fuzz suites.
- contracts/test/invariant/SystemInvariant.t.sol: non-vacuous system invariants and ghost counters.
- contracts/test/adversarial/*.t.sol: hostile constituent and callback models.
- contracts/test/fork/BasketRoutesFork.t.sol: five pinned real-route roundtrips.
- contracts/test/integration/GenesisLaunch.t.sol: full lifecycle and abort paths.
- contracts/test/integration/V4CanonicalPool.t.sol: real PoolManager hook accounting.
- contracts/test/mocks/*.sol: deterministic v2/v3 routes, TWAP pools, hostile tokens and PositionManager.
- contracts/script/DeploySystem.s.sol: deterministic eight-contract deployment and one-time setup.
- contracts/script/RehearseGenesis.s.sol: ten-tranche testnet rehearsal.
- contracts/script/VerifyDeployment.s.sol: codehash, roles, routes, pool key, balances and lock checks.
- contracts/script/CapacitySimulation.s.sol: stateful sequential fork capacity and quote ladder.

### Product and operations

- scanner/schema/*.json: admission, capacity, deployment and Founder input JSON Schemas.
- scanner/metf/*.py: pinned RPC client, admission gates, capacity orchestration, receipts, alerts and heartbeat.
- scanner/tests/*.py: fixture-backed deterministic tests.
- website/package.json and website/package-lock.json: pinned frontend toolchain.
- website/src/*.ts and website/src/*.tsx: React UI, injected-wallet connection, contract reads/writes, route quotes and stale-data gate.
- website/tests/*.test.ts and website/e2e/*.spec.ts: unit and browser coverage.
- config/chains/*.json: non-secret chain constants.
- deployments/<chainId>/*.json: generated deployment receipts consumed by every subsystem.
- release/manifest.schema.json and release/evidence/: reproducible evidence.
- scripts/verify-release.sh: single release gate.
- .github/workflows/verify.yml: public clean-clone gate.
- docs/OPS-RUNBOOK.md, docs/SECURITY-REVIEW-INTERNAL.md and LAUNCH-CHECKLIST.md: exact final semantics.

---

### Task 1: Freeze the approved design and reproducible dependency boundary

**Files:**
- Modify: MASTERPLAN.md
- Modify: docs/superpowers/specs/2026-07-09-metf-phase0-launch-design.md
- Create: dependencies.lock.json
- Create: LICENSE
- Create: .github/workflows/verify.yml
- Modify: .gitignore

**Interfaces:**
- Produces: dependencies.lock.json with name, repository, commit and localPath for every Foundry submodule.
- Produces: CI entry point ./scripts/verify-release.sh.

- [ ] **Step 1: Add the failing dependency validator**

Create scripts/validate_dependencies.py to reject missing submodules, dirty dependency commits, floating revisions and absent MIT license. Its CLI is:

~~~text
python3 scripts/validate_dependencies.py --lock dependencies.lock.json --root contracts/lib
~~~

It exits 0 only when every checked-out commit exactly equals the 40-character commit in the lock.

- [ ] **Step 2: Prove the current clean-clone boundary fails**

Run:

~~~bash
python3 scripts/validate_dependencies.py --lock dependencies.lock.json --root contracts/lib
git archive --format=tar HEAD >/tmp/metf-head.tar
~~~

Expected before implementation: non-zero because the lock and reproducible dependency metadata do not exist.

- [ ] **Step 3: Pin every dependency**

Track forge-std, openzeppelin-contracts, solady, v4-core, v4-periphery, solmate and uniswap-hooks as Git submodules. Record exact commits in dependencies.lock.json and preserve the existing remapping names.

- [ ] **Step 4: Add the release workflow shell**

The workflow checks out submodules recursively, installs pinned Foundry, Python and Node versions, then invokes only:

~~~bash
./scripts/verify-release.sh
~~~

- [ ] **Step 5: Verify and commit**

Run the validator and git diff --check. Commit only approved design, dependency and license files as:

~~~text
docs: approve phase 0 launch architecture
~~~

### Task 2: Implement terminal fee and liquidity leaf contracts

**Files:**
- Create: contracts/src/FeeCollector.sol
- Create: contracts/src/LiquidityLock.sol
- Create: contracts/test/unit/FeeCollector.t.sol
- Create: contracts/test/unit/LiquidityLock.t.sol

**Interfaces:**
- Produces: FeeCollector.configureSources(address zap,address hook,address genesis)
- Produces: FeeCollector.finalizeSources()
- Produces: FeeCollector.recordProjectFee(uint256 amount) payable
- Produces: FeeCollector.flush() returns uint256
- Produces: FeeCollector.totalProjectFeesReceived() returns uint256
- Produces: FeeCollector.recordedUnflushedFees() returns uint256
- Produces: LiquidityLock.onERC721Received(...) returns bytes4
- Produces: LiquidityLock.lockedTokenId() returns uint256

- [ ] **Step 1: Write failing FeeCollector tests**

Cover immutable non-zero recipient, setup-authority-only one-time source configuration/finalization, rejection of a fourth source, source-specific accounting, forced-ETH exclusion from the earned counter, permissionless flush and failed-recipient rollback.

- [ ] **Step 2: Run the focused test**

~~~bash
cd contracts
forge test --match-contract FeeCollectorTest -vv
~~~

Expected: compile failure because FeeCollector is absent.

- [ ] **Step 3: Implement FeeCollector**

Use this permanent surface:

~~~solidity
enum FeeSourceMode { None, Payable, AccountOnly }
constructor(address recipient_, address setupAuthority_);
function configureSources(address zap_, address hook_, address genesis_) external;
function finalizeSources() external;
function recordProjectFee(uint256 amount) external payable;
function flush() external returns (uint256 amount);
~~~

ZapRouter and GenesisEscrow are Payable sources and require msg.value == amount. FeeHook is AccountOnly because PoolManager transfers native ETH directly to FeeCollector before the Hook records the measured amount; it requires msg.value == 0 and enough unrecorded balance. finalizeSources deletes setupAuthority after storing exactly three non-zero distinct sources. flush transfers the full balance only to recipient, resets recordedUnflushedFees and never reduces totalProjectFeesReceived.

- [ ] **Step 4: Write and pass LiquidityLock tests**

The constructor receives immutable non-zero PositionManager and LiquiditySeedEscrow addresses. It implements IERC721Receiver and accepts exactly one NFT only when msg.sender is PositionManager and both operator and from are that LiquiditySeedEscrow; it stores the tokenId and rejects every later NFT. This prevents a junk-NFT first-write grief. Verify that it has no owner, rescue, approve, transfer, collect, fallback delegatecall or arbitrary-call function and that direct ETH is rejected. LiquiditySeedEscrow deploys its own Lock in its constructor, so address cycles do not require a mutable Lock setup role.

- [ ] **Step 5: Commit**

~~~text
feat: add terminal fee collector and liquidity lock
~~~

### Task 3: Rebuild METF and BasketVault accounting

**Files:**
- Modify: contracts/src/METF.sol
- Replace: contracts/src/BasketVault.sol
- Create: contracts/src/libraries/MeasuredTransfer.sol
- Replace or delete after coverage migration: contracts/test/BasketVault.t.sol
- Create: contracts/test/unit/BasketVaultBootstrap.t.sol
- Create: contracts/test/unit/BasketVaultMintRedeem.t.sol
- Create: contracts/test/unit/BasketVaultGuardian.t.sol

**Interfaces:**
- Produces: BasketVault constructor with immutable systemCommitment over chain, five system addresses and runtime codehashes
- Produces: BasketVault.configureSystem(address metf,address genesisEscrow,address liquidityLock)
- Produces: BasketVault.bootstrap(uint256[5] maxAmounts)
- Produces: BasketVault.mint(uint256[5] maxAmounts,uint256 minShares,address receiver)
- Produces: BasketVault.redeem(uint256 shares,uint256[5] minAmounts,address assetReceiver,address claimOwner)
- Produces: BasketVault.claim(address token,uint256 units,address receiver,uint256 minNetAmount)
- Produces: BasketVault.deferredUnits(address user,address token) returns uint256
- Produces: BasketVault.totalDeferredUnits(address token) returns uint256
- Produces: BasketVault.previewClaim(address user,address token,uint256 units) returns (bool queryable,uint256 quotedUnits,uint256 effectiveSupply,uint256 payout)
- Produces: BasketVault.previewMint(uint256[5] received)
- Produces: BasketVault.previewRedeem(uint256 shares)

- [ ] **Step 1: Write bootstrap failures first**

Tests prove exactly five unique immutable constituents, the constructor commitment pre-binds the complete chain/address/runtime-codehash graph, one-shot setup verifies that commitment plus reciprocal getters and then deletes setup authority, only that finalized Genesis address can bootstrap, a second bootstrap fails, every leg must arrive non-zero, virtualAsset/actualBalance and virtualShares/realSupply are at most 1e-12, real totalSupply equals 1e27 and exactly 1,000,000 base units are minted to LiquidityLock while the rest goes only to GenesisEscrow. Bootstrap rechecks committed codehashes and exact final balances before minting supply.

- [ ] **Step 2: Run and observe failure**

~~~bash
cd contracts
forge test --match-contract BasketVaultBootstrapTest -vv
~~~

- [ ] **Step 3: Implement measured transfers and bootstrap**

MeasuredTransfer records sender debit, Vault credit and recipient credit around each low-level transfer/transferFrom. It caps token-call gas, balance-query gas and copied return data to prevent gas/returndata bombs; return data is diagnostic only. Pulls require 0 < Vault credit <= sender debit <= requested; ambiguous balance increases revert. Redeem attempts each push through a gas-bounded only-self subcall so a hostile leg can revert locally and become a full claim. Outbound Vault debit is the fulfilled obligation while recipient credit is the disclosed net amount and must satisfy minNet. Every asset-moving entry point shares one reentrancy guard.

- [ ] **Step 4: Write mint/redeem and claim failures**

Tests use Math.mulDiv rounding explicitly. For token i, define ownership units `Q_i = real mETF supply + totalDeferredUnits_i`; every live mETF base unit and every Deferred-Unit owns the same fraction of that token's measured Vault balance. Mint shares are the minimum over five effective ratios using `Q_i + virtualShares` and actual assets plus one virtual base unit. Non-binding excess is returned by measured delta. Mint and previewMint remain fail-closed while any live balance is unqueryable, but an abandoned dust claim cannot permanently block mint. Before each multi-asset operation all five queryable real balances are snapshotted; immediately before return/mint every required final balance must equal its snapshot plus measured net input or minus measured debit, preventing cross-token callback/rebase drift. Redeem computes `floor(balance_i * shares / Q_i)`. A leg succeeds only when the isolated call measures the exact requested Vault debit and a positive receiver credit; any failed, zero, partial, sender-surcharge, unqueryable or gas-hostile leg rolls its token call back and converts the burned mETF shares 1:1 into per-token Deferred-Units. Asset receiver and claim owner are separate so Zap successes can reach the Router while failed-leg units belong directly to the user.

- [ ] **Step 5: Implement the permanent vault math**

Use fixed-size arrays for every five-leg public method. Reject a mint whenever any required leg rounds to zero. A claimant selects exactly `0 < units <= deferredUnits[user][token]`; the claim quotes `floor(liveBalance_i * units / Q_i)`, requires a non-zero quote and exact measured Vault debit inside the isolated self-call, then destroys only those paid units. Failed or partial token calls preserve every unit atomically. User-selected unit chunks preserve liveness under permanent anti-whale/max-transfer limits; extra floor dust can only benefit remaining ownership units. Positive and negative rebases, donations and cross-callback balance changes therefore accrue proportionally to current holders and deferred claimants; no fixed nominal or senior claim bucket exists.

- [ ] **Step 6: Add bounded Guardian behavior**

Implement reversible mint pause and quarantine, quarantine forcing the global mint pause, max 24-hour redeem pause, seven-day open cooldown, early unpause and irreversible renounce. Renounce atomically clears every active mint pause, quarantine and redeem pause before deleting Guardian authority, so no restriction can become permanent. No function may alter the basket, METF, Genesis, lock or free assets.

- [ ] **Step 7: Run tests and commit**

~~~bash
FOUNDRY_SRC=test/unit FOUNDRY_TEST=test/unit FOUNDRY_SCRIPT=test/unit \
  forge test --force --match-path 'test/unit/BasketVault*.t.sol' --summary
forge fmt --check src/BasketVault.sol test/unit/BasketVault*.t.sol
~~~

The temporary source-root isolation compiles the real production Vault and its 101 unit tests while the pre-plan Zap/Genesis/Hook consumers still target the replaced ABI. Tasks 5, 6 and 8 remove that isolation need; Task 17 rejects the release unless the normal whole-repository build passes.

Commit:

~~~text
feat: enforce proportional five-asset vault accounting
~~~

### Task 4: Prove vault accounting against hostile constituents

**Files:**
- Create: contracts/test/mocks/AdversarialTokens.sol
- Create: contracts/test/adversarial/BasketVaultAdversarial.t.sol
- Create: contracts/test/invariant/SystemInvariant.t.sol
- Delete after coverage migration: contracts/test/VaultInvariant.t.sol
- Modify: contracts/foundry.toml

**Interfaces:**
- Consumes: Task 3 vault surface.
- Produces: ghost counters successfulBootstrap, successfulMint, successfulRedeem, deferredClaim, paidClaim.

- [ ] **Step 1: Add hostile token models**

Include inbound/outbound fee-on-transfer through 100 percent, false-return, no-return, malformed/oversized/gas-burning return and balance data, partial/zero/surcharge debit, permanent transfer maximum, sender/receiver blacklist, positive/negative rebase, donation, pause and callback/reentrancy behavior. Every configured branch needs deterministic observable evidence; probabilistic fuzz selection alone is insufficient.

- [ ] **Step 2: Add adversarial assertions**

Assert no phantom shares, no double claim, no fixed-claim seniority, one failed leg never loses the other four, and donations cannot increase the donor's redemption beyond donated value. Positive/negative rebases must change mETF holders and deferred Claim-Units pro rata; claim order may differ only by bounded floor dust.

- [ ] **Step 3: Replace the vacant invariant harness**

Bootstrap in setUp as the authorized Genesis actor. Deterministically prime real successful mint, healthy redeem, one-leg deferred redeem with four healthy payments and selected-unit claim paths before randomized calls. Handlers record counters only after exact postconditions; expected Vault reverts may be contained, but the handler itself runs with `fail_on_revert = true`. Independent ghost supply and per-token `Q_i` transitions, complete Genesis/Lock/actor balance sums, and complete per-owner Deferred-Unit sums must match chain state. Exact mulDiv formulas and overflow-safe 512-bit rate comparisons prove that redeem/claim rounding never reduces remaining asset-per-unit and virtualized mint rates never decrease. Donation and slash actions change only assets and are checked as explicit exogenous transitions.

- [ ] **Step 4: Run required depth**

~~~bash
cd contracts
FOUNDRY_PROFILE=task4_adversarial \
  forge test --force --match-path 'test/adversarial/*.t.sol' --summary
FOUNDRY_PROFILE=task4_invariant \
  forge test --force --match-path 'test/invariant/*.t.sol' -vv
~~~

The isolated profiles compile the real production Vault without the not-yet-migrated legacy consumers. Expected: both adversarial fuzz functions run 10,000 cases each; all four invariants pass 500 runs at depth 128 with `fail_on_revert = true`; the call table contains only the six explicit handler actions, each with non-zero calls and zero handler reverts.

- [ ] **Step 5: Commit**

~~~text
test: prove vault behavior against hostile tokens
~~~

### Task 5: Rebuild ZapRouter with finalized routes and single fees

**Files:**
- Replace: contracts/src/ZapRouter.sol
- Create: contracts/src/libraries/RouteTypes.sol
- Create: contracts/test/unit/ZapRouterRoutes.t.sol
- Create: contracts/test/unit/ZapRouterFees.t.sol
- Create: contracts/test/adversarial/ZapRouterFailures.t.sol

**Interfaces:**
- Produces: setRoute(uint8 index,Route calldata route)
- Produces: finalizeRoutes(bytes32 expectedRouteHash)
- Produces: zapIn(uint256[5] ethSplits,uint256[5] minTokenOut,uint256 minShares,address receiver)
- Produces: zapOut(uint256 shares,uint256[5] minEthPerLeg,uint256 minTotalEth,address receiver)
- Produces: executeGenesisBasket(uint256[5] minTokenOut) payable
- Produces: seedMint(uint256[5] ethSplits,uint256[5] minTokenOut,uint256 minShares,address receiver) payable
- Produces: claimFailedLeg(address token,uint256 units,address receiver,uint256 minNetAmount)
- Produces: previewFailedLegClaim(address user,address token,uint256 units)

- [x] **Step 1: Write route finalization failures**

Exactly five configured routes, immutable v2/v3 infrastructure and runtime codehashes, WETH endpoints, factory/pool reciprocity, enabled v3 fee tier, pool existence and the domain-bound expected route hash are required. After finalizeRoutes every setter permanently reverts and setup authority is erased.

- [x] **Step 2: Write fee and no-double-fee failures**

Zap-in charges `mulDiv(msg.value,100,10000)` once and requires explicit splits summing to the net amount. Zap-out charges the same formula once on measured aggregate WETH after successful underlying swaps. executeGenesisBasket accepts only Genesis, forces exact fifths and charges no second fee. seedMint accepts only LiquiditySeedEscrow, forces both caller and share receiver to that escrow, and charges no project fee.

- [x] **Step 3: Implement fixed five-leg execution**

All acquired-token accounting uses five-token baseline and sibling-integrity checks. A normal Zap-in atomically reverts on a bad leg and returns only measured current-operation excess. Zap-out redeems to the router while Vault-deferred units belong directly to the initiator, isolates each failed sale, directly returns an exact untaxed failed leg when possible, returns successful ETH net of one aggregate fee and otherwise books pro-rata Inventory-Units with selected `minNet` claims. Forced token/WETH/ETH balances are never swept.

- [x] **Step 4: Run focused tests**

~~~bash
cd contracts
forge test --match-path 'test/unit/ZapRouter*.t.sol' -vv
forge test --match-path 'test/adversarial/ZapRouter*.t.sol' -vv
~~~

- [x] **Step 5: Commit**

~~~text
feat: finalize single-fee zap routes
~~~

Completed in `14e68e8`: 23 route tests, 14 fee/real-Vault tests, 16 adversarial tests and 10,000 fee-fuzz cases passed. Optimized ZapRouter runtime is 22,246 bytes, leaving 2,330 bytes below EIP-170.

### Task 6: Implement the canonical exact-input Uniswap v4 hook

**Files:**
- Replace: contracts/src/FeeHook.sol
- Create: contracts/test/unit/FeeHookCanonical.t.sol
- Create: contracts/test/integration/V4CanonicalPool.t.sol
- Create: contracts/test/adversarial/FeeHookCallback.t.sol

**Interfaces:**
- Produces: canonicalPoolId() returns PoolId
- Produces: projectFeeBps() returns uint16
- Produces: reduceProjectFee(uint16 newBps)
- Produces: renounceGuardian()
- Uses: beforeInitialize, beforeSwap and afterSwap only.

- [x] **Step 1: Make canonical-key and exact-output tests fail**

Use a real v4 PoolManager harness. Only currency pair native ETH/METF, fee 3000, tick spacing 60 and address(this) hook pass. Both exact-output directions and every other key revert.

- [x] **Step 2: Add fee-equation tests**

For ETH to METF, charge floor(actual gross ETH input * bps / 10000). For METF to ETH, charge floor(actual gross ETH output * bps / 10000). Verify PoolManager deltas settle exactly: PoolManager takes native ETH directly to FeeCollector, then the Hook records that exact amount through the AccountOnly source mode, without ever holding ETH itself. Verify a pool swap never invokes Zap fees.

- [x] **Step 3: Implement minimal hook permissions**

Return only the permission bits required by the tested beforeInitialize/beforeSwap/afterSwap path and return-delta accounting. Hard-code static LP fee and tick spacing checks; remove every dynamic-fee and sniper-decay branch.

- [x] **Step 4: Implement irreversible breaker**

Guardian may choose newBps only when newBps is lower than current bps. Zero is terminal. Renounce permanently disables the call.

- [x] **Step 5: Run integration and commit**

~~~bash
cd contracts
forge test --match-path 'test/unit/FeeHookCanonical.t.sol' -vv
forge test --match-path 'test/integration/V4CanonicalPool.t.sol' -vv
forge test --match-path 'test/adversarial/FeeHookCallback.t.sol' -vv
~~~

Commit:

~~~text
feat: charge canonical v4 eth-side project fee
~~~

Completed in `25145f9` with deployment hardening in `5b4a642`: 9 canonical unit tests, 6 real-PoolManager integration tests, 6 adversarial callback/partial-fill/forced-ETH tests and one real CREATE2-mined `0x20cc` Hook deployment passed. Optimized FeeHook runtime is 5,331 bytes. The legacy dynamic-fee/sniper test was retired; Exact-Output remains explicitly unsupported in both directions.

### Task 7: Implement EIP-712 capacity receipts and pinned TWAP adapters

**Files:**
- Create: contracts/src/libraries/CapacityReceipt.sol
- Create: contracts/src/interfaces/ITwapSource.sol
- Create: contracts/src/libraries/V2Twap.sol
- Create: contracts/src/libraries/V3Twap.sol
- Create: contracts/test/unit/CapacityReceipt.t.sol
- Create: contracts/test/unit/GenesisTwap.t.sol

**Interfaces:**
- Produces struct CapacityReceiptData(chainId,genesis,routesHash,snapshotBlock,snapshotTimestamp,cap,founderNotional,expiresAt,nonce)
- Produces: hashCapacityReceipt(CapacityReceiptData)
- Produces: v2 checkpoint and fixed-window rate calculation.
- Produces: v3 observe-based fixed-window rate calculation.

- [x] **Step 1: Write signature failures**

Reject wrong chain, escrow, routes hash, signer, nonce, expired signature, future timestamp, snapshot older than one hour, cap above immutable maxRaise and founder notional not fully prefunded.

- [x] **Step 2: Write deterministic TWAP vector tests**

V2 uses two stored cumulative observations over a bounded 30-to-60-minute interval and rejects reversed chronology, impossible UQ112x112 averages, malformed endpoints and returndata bombs. Task 8 must store the latest eligible start observation and a genuine end observation at the fundraising window close. V3 queries the exact delayed interval `[windowEnd - 1800, windowEnd]` via `observe([endSecondsAgo + 1800,endSecondsAgo])`, including canonical negative-tick rounding and both ratio branches. Neither source may ratchet to current spot or silently fall back.

- [x] **Step 3: Implement libraries and pass tests**

~~~bash
cd contracts
forge test --match-path 'test/unit/CapacityReceipt.t.sol' -vv
forge test --match-path 'test/unit/GenesisTwap.t.sol' -vv
~~~

- [x] **Step 4: Commit**

~~~text
feat: pin genesis capacity and twap receipts
~~~

Completed in `5cae76b` with two-phase authentication hardening in `2594703`: 24 CapacityReceipt and 29 deterministic/adversarial TWAP tests passed. The EIP-712 receipt binds all nine fields and a fixed domain, accepts only canonical low-s 65-byte signatures and enforces one-hour snapshot/expiry freshness. Genesis first calls `authenticate` for signature/static validity, then consumes the nonce and applies live cap/prefund checks; an invalid signature can therefore never masquerade as an objective Refund condition.

### Task 8: Rebuild the complete Genesis state machine

**Files:**
- Replace: contracts/src/GenesisEscrow.sol
- Create: contracts/test/unit/GenesisStates.t.sol
- Create: contracts/test/unit/GenesisParticipants.t.sol
- Create: contracts/test/unit/GenesisTranches.t.sol
- Create: contracts/test/integration/GenesisLaunch.t.sol

**Interfaces:**
- Produces enum State Configured,Open,Committed,Executing,LiquidityPending,Finalized,Refund,Recovery.
- Produces graph-independent constructor plus one-shot configureSystem(SystemConfig) with reciprocal codehash checks and setup erasure.
- Produces: open(CapacityReceiptData,bytes signature)
- Produces: deposit(), withdraw(uint256)
- Produces: checkpointV2Start(), checkpointV2End()
- Produces: commit(CapacityReceiptData,bytes signature)
- Produces: commitTranche(bytes32 commitment)
- Produces: executeTranche(uint256 amount,uint256[5] minOut,bytes32 salt)
- Produces: expireTranche(), enterRefund(), enterRecovery()
- Produces: previewRefundToken(address,uint8,uint256)
- Produces independent claimRefundETH(address), claimRefundToken(uint8,uint256,address,uint256), claimMETF(address), claimRecoveryFee(address).

- [x] **Step 1: Encode every state transition as a failing table test**

Every action is tested from every state. open starts exactly 72 hours; commit deadline is window end plus one hour and the shared execution/liquidity deadline is window end plus seven days. Terminal states cannot leave. The graph-independent Genesis/Seed CREATE2 constructors plus deterministic SystemDeployer CREATE nonces for Vault/METF must be proven without an initcode fixed point.

- [x] **Step 2: Test participant and reserved-fee accounting**

Deposits and withdrawals are permitted only in Open and only in 500-wei increments. The 1 percent fee is reserved once and the net budget is exactly divisible by five. Refund uses tracked remaining ETH plus five live Remaining-Unit ledgers with selected partial token units, exact debit, positive credit and minNet; no nominal Snapshot/Senior claims. Effects precede calls and a failed token claim remains open.

- [x] **Step 3: Test tranche commit/reveal**

Commit delay is inclusive at +50 blocks, expiry exclusive at +1200, successful-tranche cooldown 12 minutes, first-to-last execution at least two hours, normal tranche 5 to 10 percent, final remainder exempt only from the 5-percent floor but never from minExecutable/max, and every leg exactly 20 percent. A tranche may not create an unexecutable remainder. Each minOut uses one rounding and is at least `floor(leg ETH * immutable referenceRateX18 * 97 / 1e20)`.

- [x] **Step 4: Implement state machine and one-time bootstrap**

After all net execution, approve exactly observed five balances to Vault and call bootstrap once. Assert totalSupply 1e27, then enter LiquidityPending. Genesis distribution is disabled until LiquiditySeedEscrow proves the NFT lock and calls finalize.

- [x] **Step 5: Test Refund and Recovery after partial work**

Refund returns remaining ETH plus actual five-asset shares. Recovery returns backed METF plus each user's reserved-fee share; only the Founder can recover unused, separate seed capital through LiquiditySeedEscrow.

- [x] **Step 6: Run and commit**

Completed in `d07a60c` and independently re-reviewed after the liveness fixes
in `e45c79f`: selected-leg Refunds no longer depend on hostile siblings; every
accepted tranche leaves a mathematically executable remainder; the 8 x 16
state matrix proves the exact state guard; and normal plus via-IR integration
passes 8/8. The final focused gate passes 65/65 unit tests, both Genesis fuzz
properties at 10,000 runs, and 34,175,913 independent remainder-boundary
comparisons. `GenesisEscrow` is 23,447 bytes, leaving 1,129 bytes below EIP-170.

~~~bash
cd contracts
forge test --match-path 'test/unit/Genesis*.t.sol' -vv
forge test --match-path 'test/integration/GenesisLaunch.t.sol' -vv
~~~

Commit:

~~~text
feat: close genesis launch state machine
~~~

### Task 9: Atomically seed and permanently lock the canonical pool

**Files:**
- Modify: contracts/foundry.toml
- Modify: contracts/src/BasketVault.sol
- Modify: contracts/src/ZapRouter.sol
- Create: contracts/src/LiquiditySeedEscrow.sol
- Create: contracts/src/libraries/LiquiditySeedValidation.sol
- Create: contracts/test/unit/LiquiditySeedEscrow.t.sol
- Create: contracts/test/unit/LiquiditySeedMathProperties.t.sol
- Create: contracts/test/integration/SeedLockFinalize.t.sol
- Create: contracts/test/integration/SeedRealVault.t.sol
- Create: contracts/test/mocks/MockV4PositionManager.sol

**Interfaces:**
- Produces: constructor that deploys LiquidityLock(positionManager,address(this)) and exposes lock()
- Produces: fund() payable
- Produces: seedAndLockAndFinalize() with no caller-controlled execution parameters
- Produces: recoverFounderSeed(address receiver)
- Consumes: ZapRouter.executeSeedBasket, BasketVault.seedMint, LiquidityLock and Genesis finalization callback.

- [x] **Step 1: Write atomicity failures**

Revert all state if proportional mint, pool initialization, full-range NFT mint, NFT transfer, ownerOf(lock) verification or Genesis finalization fails.

- [x] **Step 2: Write custody-boundary failures**

Only Founder can prefund before `open()`. The Escrow constructor deploys the unique LiquidityLock bound to itself and the immutable PositionManager. The Escrow cannot receive participant assets, change recipients or recover in Finalized. Recovery exists only in `Refund` or `Recovery`, is Founder-only and sends only tracked unused seed ETH; forced ETH and foreign tokens are never swept.

- [x] **Step 3: Implement full-range seed**

Commit only the graph, Founder basket ETH and LP-native budget. Atomically derive five 3-percent-haircut minimums from measured Genesis execution, buy equal ETH legs, mint against the real Vault ratios, cap donation recognition, apply the conservative valuation haircut, initialize the canonical pool and calculate full-range liquidity at the protocol usable ticks for spacing 60. The resulting PositionManager tokenId is stored once, transferred directly to LiquidityLock and verified through ownerOf before Genesis.finalize; surplus seed mETF is locked with it.

- [x] **Step 4: Run and commit**

~~~bash
cd contracts
FOUNDRY_PROFILE=task5_unit forge test --match-path 'test/unit/LiquiditySeedEscrow.t.sol' -vv
FOUNDRY_PROFILE=task5_unit forge test --match-path 'test/unit/LiquiditySeedMathProperties.t.sol' --fuzz-runs 10000 -vv
FOUNDRY_PROFILE=task9_integration forge test --match-path 'test/integration/SeedRealVault.t.sol' -vv
FOUNDRY_PROFILE=task9_integration forge test --match-path 'test/integration/SeedLockFinalize.t.sol' -vv
~~~

Closed 10 July 2026 after independent re-review: the unit gate passes 314/314 with each of seven seed-math properties at 10,000 runs; the actual BasketVault/METF integration passes 2/2; the upstream real-v4 PositionManager settlement, immediate buy/sell, NFT lock and Finalized path pass 1/1 under the isolated `task9_integration` via-IR profile. The rounding counterexample is fixed with ceil/ceil arithmetic, failed redeem legs remain claimable despite positive minimums, State 5 has no Founder recovery path, States 6/7 recover only tracked seed ETH, and production size/build checks remain below EIP-170.

Commit:

~~~text
feat: atomically seed lock and finalize liquidity
~~~

### Task 10: Deterministic deployment, setup erasure and receipts

**Files:**
- Replace: contracts/script/DeployMainnet.s.sol
- Replace: contracts/script/DeployTestnet.s.sol
- Delete: contracts/script/TransferOwnership.s.sol
- Create: contracts/script/DeploySystem.s.sol
- Create: contracts/script/VerifyDeployment.s.sol
- Create: contracts/test/integration/DeploymentGraph.t.sol
- Create: deployments/schema.json

**Interfaces:**
- Produces: deployments/<chainId>/<timestamp>.json.
- Receipt fields include chainId, gitCommit, solc, evmVersion, constructor args, CREATE2 salts, codehashes, transactions, roles, route hash, pool key and explorer verification URLs.

- [ ] **Step 1: Make the dependency-graph test fail**

Assert deterministic Genesis bootstrap address, Hook permission bits, one-time METF/Vault binding, finalized FeeCollector sources, finalized routes and deleted setup authority on every contract.

- [ ] **Step 2: Implement CREATE2 deployment order**

Order: BasketVault with immutable five-token basket and setup authority, METF bound immutably to Vault, FeeCollector, ZapRouter, mined FeeHook, GenesisEscrow, then LiquiditySeedEscrow which creates the eighth contract LiquidityLock in its constructor. Bind Vault once to METF/Genesis/Lock, bind Genesis once to SeedEscrow, finalize FeeCollector sources, set/finalize exactly five routes, verify the complete graph, then erase every remaining setup authority. Genesis authorization is the finalized address recorded by Vault and the receipt additionally proves its CREATE2 derivation.

- [ ] **Step 3: Generate and schema-validate receipt**

No private key, seed phrase or secret value is serialized. Mainnet script uses --resume preparation and dry-run only; broadcasting is never part of verify-release.

- [ ] **Step 4: Run and commit**

~~~bash
cd contracts
forge test --match-path 'test/integration/DeploymentGraph.t.sol' -vv
forge script script/DeploySystem.s.sol:DeploySystem --sig 'dryRun(uint256)' 46630 -vv
~~~

Commit:

~~~text
feat: deploy deterministic eight-contract system
~~~

### Task 11: Pin and prove all five real basket routes

**Files:**
- Replace: contracts/test/fork/BasketRoutesFork.t.sol
- Create: config/chains/4663.json
- Create: scanner/fixtures/routes-4663.json
- Create: release/evidence/4663/README.md

**Interfaces:**
- Produces one route record per constituent with snapshotBlock, snapshotBlockHash, venue, router, pool, fee/path, token codehash and roundtrip evidence.

- [x] **Step 1: Discover and freeze current routes**

At one explicit Mainnet block, independently verify token address, decimals, codehash, v2/v3 venue, pool and router for all five coins. Record sources and on-chain call evidence.

- [x] **Step 2: Run one exact roundtrip per coin**

Each fork test buys with native ETH, transfers the token through a second address, approves, sells and records actual ETH returned. Unknown, honeypot-like or broken legs fail rather than skip.

- [x] **Step 3: Enforce pinned forks**

~~~bash
cd contracts
FOUNDRY_PROFILE=routes_fork RUN_FORK=true forge test --force --match-contract BasketRoutesForkTest -vv
~~~

Expected: five named passing tests and zero skip.

- [x] **Step 4: Commit**

~~~text
test: pin five basket route roundtrips
~~~

Closed 10 July 2026: 5/5 named block-pinned roundtrips passed with zero failures and zero skips. The gate binds token codehash/decimals/supply, pool facts and every documented v2/v3/v4 infrastructure codehash. Independent re-review approved the evidence. `config/chains/4663.json` intentionally remains a pre-deployment route-candidate manifest: Task 10 must derive the ZapRouter-domain-bound `routeHash` from the real deployment graph before Task 12 can issue an admission receipt.

### Task 12: Make scanner admissions reproducible and fail-closed

**Files:**
- Replace: scanner/scan.py
- Create: scanner/metf/rpc.py
- Create: scanner/metf/admission.py
- Create: scanner/metf/receipt.py
- Create: scanner/schema/admission-receipt.schema.json
- Create: scanner/tests/test_admission.py
- Create: scanner/tests/test_receipts.py

**Interfaces:**
- Produces: scanner scan --chain 4663 --block <number> --tokens config/chains/4663.json --out <dir>.
- Every mandatory gate has status pass or fail; unknown is represented separately and blocks admission.

- [ ] **Step 1: Write fail-closed truth-table tests**

Bytecode, admin/code freeze, route roundtrip, real LP lock, holder concentration, minimum TWAL, age and trading continuity each block admission on false or unknown. Contract holders are excluded only with a classified codehash and evidence.

- [ ] **Step 2: Write receipt-reproducibility tests**

Receipt includes block number/hash, UTC, chain ID, Git commit, scanner version, token/pool/router codehashes, route hash, raw-response SHA-256 hashes, every gate and exact reproduce command.

- [ ] **Step 3: Implement pinned RPC and raw evidence**

Every eth_call, eth_getCode and eth_getStorageAt uses the explicit block tag. API snapshots are stored byte-for-byte and hashed; missing pagination is a hard incomplete result.

- [ ] **Step 4: Separate concentration from LP-lock proof**

LP-lock pass requires verifiable locker or irrevocable NFT ownership evidence. EOA concentration cannot stand in for it.

- [ ] **Step 5: Run and commit**

~~~bash
python3 -m unittest discover -s scanner/tests -p 'test_*.py' -v
~~~

Commit:

~~~text
feat: emit fail-closed basket admission receipts
~~~

Partial checkpoint 10 July 2026 (Task 12 remains open): the independently reviewed trust core passes 74/74 tests and content-addresses the Task-10/Task-11 deployment, route, codehash, role and Git-provenance graph. It deliberately emits `launchable=false`: a clean Source-A runtime rebuild, verified MPT/state-root proofs and the seven scanner-owned live collectors are not implemented yet and therefore remain `UNKNOWN`.

### Task 13: Build the capacity and Founder-budget engine

**Files:**
- Create: contracts/script/CapacitySimulation.s.sol
- Create: scanner/metf/capacity.py
- Create: scanner/schema/capacity-receipt.schema.json
- Create: scanner/tests/test_capacity.py
- Create: config/capacity-policy.json

**Interfaces:**
- Produces: capacity receipt containing C_i, maxRaise, minExecutableTranche, minRaise, perWalletCap, quote ladder, founder basket notional, LP ETH, gas reserve, 25 percent margin, snapshot and supply split.

- [ ] **Step 1: Write deterministic formula tests**

Assert maxRaise = min(C_i) / 0.99, minRaise = max(1 ETH, 10 * minExecutableTranche), perWalletCap = min(0.5 ETH, 10 percent maxRaise), each leg is at most 10 percent of route-specific 24-hour TWAL and final budget adds exactly 25 percent safety margin.

- [ ] **Step 2: Implement stateful sequential fork simulation**

For each candidate total raise, replay Genesis tranches plus Founder proportional mint against one persistent fork. Reject when any tranche or cumulative path exceeds 2 percent modeled price impact. Use binary search and record the weak leg.

- [ ] **Step 3: Implement pool quote ladder**

Simulate both directions at 0.01, 0.025 and 0.05 ETH and binary-search maximum recommended order. Price impact excludes the displayed 1 percent project and 0.30 percent LP fees. Less than 0.05 ETH blocks launch.

- [ ] **Step 4: Emit EIP-712 payload**

The JSON contains both human-readable values and the exact typed-data digest for the immutable CapacitySigner. It never signs or requests a private key.

- [ ] **Step 5: Run and commit**

~~~bash
python3 -m unittest scanner.tests.test_capacity -v
cd contracts
forge script script/CapacitySimulation.s.sol:CapacitySimulation --sig 'dryRun(string)' ../config/chains/4663.json -vv
~~~

Commit:

~~~text
feat: calculate bounded genesis and lp capacity
~~~

### Task 14: Make watchdog incidents operational

Completed with a detection-only, exact-route watchdog: incident identity and
generation are stable across repeat/recovery/recurrence; one flock-guarded,
atomically replaced runtime file prevents `loop`/`health` lost updates; a
separate monotonic thread emits the fixed minute heartbeat; unsupported or
unknown route/honeypot results and excessive structured roundtrip loss alert
fail-closed. The focused Python 3.9 suite passes 17/17 after independent review.

**Files:**
- Replace: scanner/watch.py
- Create: scanner/metf/incidents.py
- Create: scanner/metf/heartbeat.py
- Create: scanner/tests/test_watchdog.py
- Create: scanner/schema/incident.schema.json

**Interfaces:**
- Produces stable incidentId, openedAt, lastSeenAt, resolvedAt, severity, gate, token, route and evidence hash.
- Produces one heartbeat per minute; three missed heartbeats are alertable.

- [x] **Step 1: Write incident lifecycle tests**

Repeated identical failures update one incident; recovery resolves it; recurrence opens a new generation. Unknown route health, unknown honeypot result and high roundtrip loss all alert.

- [x] **Step 2: Write heartbeat failures**

Three consecutive missing intervals create one critical heartbeat incident. A restored interval resolves it. Loop exceptions make the health command non-zero.

- [x] **Step 3: Implement detection-only watchdog**

No key or transaction code is accepted. The emitted suggested action may name pauseMints, but only the human Guardian can submit it.

- [x] **Step 4: Run and commit**

~~~bash
python3 -m unittest scanner.tests.test_watchdog -v
~~~

Commit:

~~~text
feat: add resolvable watchdog incidents and heartbeat
~~~

### Task 15: Replace the demo with a typed wallet application

**Files:**
- Replace: website/index.html
- Replace: website/styles.css
- Delete: website/app.js
- Create: website/package.json
- Create: website/package-lock.json
- Create: website/tsconfig.json
- Create: website/vite.config.ts
- Create: website/src/main.tsx
- Create: website/src/App.tsx
- Create: website/src/state.ts
- Create: website/src/contracts.ts
- Create: website/src/quotes.ts
- Create: website/src/transactions.ts
- Create: website/src/format.ts
- Create: website/src/config.ts

**Interfaces:**
- Produces WalletState disconnected, wrongChain, connected, rpcUnavailable.
- Produces QuoteState idle, loading, fresh, stale, unavailable.
- Produces three actions buy, sellToETH and redeemInKind.

- [x] **Step 1: Scaffold pinned TypeScript tests**

Use React 19.2.7 and viem 2.55.0 directly for injected-provider reads/writes, without wagmi. Use Vitest for quote/state/component tests and Playwright for browser flows. Pin Node 24.18.0, npm 11.16.0, TypeScript 7.0.2, Vite 8.1.4, @vitejs/plugin-react 6.0.3, React/react-dom 19.2.7, Vitest 4.1.10 and Playwright 1.61.1 exactly; npm ci must be deterministic.

- [x] **Step 2: Write stale and route-selection tests**

Quotes expire after 15 seconds or 200 blocks. Missing data disables writes. Buy and ETH-sell compare complete unsplit Pool versus Zap net outputs and select one; redeemInKind never depends on ETH quotes.

- [x] **Step 3: Implement chain and contract state**

Load only schema-valid deployment receipts. Read eight contract addresses, five tokens, route hash, canonical pool key, balances, claims, pauses, quarantine and Genesis state. Never show fixture or fallback values as live.

- [x] **Step 4: Implement transaction confirmation**

Show selected route, expected and minimum output, project/LP/underlying/gas/impact costs, quote block/time, failure behavior and UNAUDITED confirmation before writeContract.

- [x] **Step 5: Replace all public copy**

Remove 100-percent-backed, always-redeem, fixed-20-percent, every-transaction-fee, audit and legal-classification claims. Permanently display UNAUDITED and the exact risks in spec section 8.

- [x] **Step 6: Build and commit**

~~~bash
cd website
npm ci
npm test
npm run build
~~~

Commit:

~~~text
feat: ship transparent three-action metf app
~~~

Closed 10 July 2026 after independent re-review: deterministic install, 77/77 unit/component tests, TypeScript and production build pass. The app accepts only a schema-valid deployment receipt and live runtime/codehash evidence, has no fixture fallback, compares complete Pool/Zap quotes, encodes canonical v4 exact-input calldata locally, rechecks capabilities after approvals and immediately before every write, and keeps in-kind redemption independent. Pool buy and pool sell have direction-specific trust graphs: the independent pool exit survives unrelated Vault/Genesis/Seed/Lock/PositionManager/Zap drift, while trustworthy `Recovery` always remains Zap-only. UNAUDITED and exact risk/cost language are permanent. The exhaustive injected-wallet Playwright matrix remains Task 16 and is not implied by this closure.

### Task 16: Prove the complete browser experience

**Files:**
- Create: website/tests/quotes.test.ts
- Create: website/tests/state.test.ts
- Create: website/e2e/app.spec.ts
- Create: website/e2e/fixtures.ts
- Create: website/playwright.config.ts

**Interfaces:**
- Consumes: deterministic injected EIP-1193 fixture and deployment receipt.
- Produces screenshots and Playwright report under release/evidence/46630/<commit>/browser.

- [x] **Step 1: Cover all required states**

Test 1440 px and 390 px, disconnected, wrong chain, connected, RPC failure, stale quote, missing quote, buy through both route winners, sell through both route winners, in-kind redeem, all eight Genesis states, pause, quarantine, deferred claim and Refund.

- [x] **Step 2: Enforce console cleanliness**

Fail on unexpected console error, unhandled rejection, failed resource or accessibility-critical violation.

- [x] **Step 3: Run and commit**

~~~bash
cd website
npm run test:e2e
~~~

Commit:

~~~text
test: verify every launch browser state
~~~

Closed 10 July 2026 in `8534890f82dec0da5cd52ac80a5fa799aeec8392` after independent re-review: 79/79 unit/component tests and 50/50 Playwright cases pass. Twenty-five deterministic EIP-1193/ABI flows run at both 1440 × 1100 and 390 × 844, execute both Pool/Zap buy and sell winners, enforce approval → fresh requote where required, cover all eight Genesis states and every specified failure/degraded mode, and block console/page/resource/HTTP errors, horizontal overflow plus Axe `serious`/`critical` findings. The run found and fixed an invalid confirmation timestamp formatter and incomplete ARIA table roles. The complete report and 50 screenshots are archived under `release/evidence/46630/8534890f82dec0da5cd52ac80a5fa799aeec8392/browser`.

### Task 17: Create the single clean-clone release gate

**Files:**
- Create: scripts/verify-release.sh
- Create: scripts/validate_manifest.py
- Create: scripts/check_public_copy.py
- Create: release/manifest.schema.json
- Modify: .github/workflows/verify.yml

**Interfaces:**
- Produces one non-interactive command with component logs and a final machine-readable summary.

- [ ] **Step 1: Add failing verifier self-tests**

The verifier must fail on unformatted Solidity, missing submodule, skipped required fork, vacant invariant, scanner test failure, website test failure, forbidden public copy, manifest hash mismatch or evidence outside the declared commit.

- [ ] **Step 2: Implement ordered gates**

Order: dependency validation, forge fmt, build and sizes, static analysis, unit, 10k fuzz, 500x128 invariants, five pinned forks, scanner tests, capacity tests, website unit/build/e2e, public-copy scan and manifest validation.

- [ ] **Step 3: Run from a clean clone**

~~~bash
tmpdir=$(mktemp -d)
git clone --recurse-submodules . "$tmpdir/meme-etf"
cd "$tmpdir/meme-etf"
./scripts/verify-release.sh
~~~

Expected: zero with no network-dependent test silently skipped.

- [ ] **Step 4: Commit**

~~~text
ci: enforce reproducible launch release gate
~~~

### Task 18: Perform a fresh complete Robinhood testnet rehearsal

**Files:**
- Create: contracts/script/RehearseGenesis.s.sol
- Create: release/evidence/46630/<gitCommit>/deployment.json
- Create: release/evidence/46630/<gitCommit>/genesis.json
- Create: release/evidence/46630/<gitCommit>/verification.json
- Modify: docs/DEPLOYMENTS.md

**Interfaces:**
- Produces source verification URLs for all eight contracts and transaction evidence for ten successful tranches, Vault bootstrap, pool seed, NFT lock and Finalized.

- [ ] **Step 1: Run local anvil rehearsal**

Deploy controlled v2/v3 routes and all eight production contracts. Execute deposits, withdrawal, valid receipt, ten consecutive tranches, bootstrap, seed, lock, finalization, participant claim, Zap buy/sell and in-kind redeem.

- [ ] **Step 2: Run testnet dry-run and preflight**

Check RPC chain ID 46630, deployer test ETH, known PoolManager/PositionManager availability, explorer API and source verifier without broadcasting.

- [ ] **Step 3: Broadcast only testnet contracts**

Use a local non-production test key funded only with faucet ETH. Archive transaction receipts immediately. Never use Mainnet or Founder capital.

- [ ] **Step 4: Verify every source and replay lifecycle**

All eight sources, constructor args and codehashes must verify. Complete ten real testnet tranches and the atomic seed-lock-finalize path. If chain infrastructure lacks a required deployment, deploy controlled mocks and label them testnet-only in every receipt.

- [ ] **Step 5: Commit evidence**

~~~text
testnet: archive complete phase 0 launch rehearsal
~~~

### Task 19: Synchronize security review, public docs and Founder handoff

**Files:**
- Replace: README.md
- Replace: contracts/README.md
- Replace: scanner/README.md
- Replace: website/README.md
- Replace: docs/OPS-RUNBOOK.md
- Replace: docs/SECURITY-REVIEW-INTERNAL.md
- Replace: docs/AUDIT-PREP.md
- Replace: LAUNCH-CHECKLIST.md
- Create: config/founder-input.schema.json
- Create: config/founder-input.example.json
- Create: docs/MAINNET-SIGNING-RUNBOOK.md

**Interfaces:**
- Produces a Founder manifest without secrets.
- Produces one runbook row per Mainnet transaction: command, expected output, evidence, signer, signature type and abort condition.

- [ ] **Step 1: Perform independent multi-pass security review**

Threat-model trust boundaries, discover findings, validate each plausible critical/high issue and either fix it with a regression or record it as resolved evidence. Launch gate requires zero known unresolved critical/high findings.

- [ ] **Step 2: Synchronize exact semantics**

Document fixed basket, drift, two routes, one fee per route, bypassable direct paths, claims, Guardian limits, no audit, no multisig, static LP fee, no Sniper tax, no rotation and no guaranteed NAV floor.

- [ ] **Step 3: Generate Founder input example**

Include addresses, beneficiary identity field, capital values, UTC launch times, GitHub/tag, domain, monitoring, distribution and signed risk acceptance. Use explicit sentinel example values that fail production validation; never include private material.

- [ ] **Step 4: Write Mainnet signing runbook**

End immediately before each actual Founder signature. Include fresh one-hour admission/capacity refresh and explicit abort on stale snapshot, codehash mismatch, insufficient seed, route failure, source-verification failure or any red release gate.

- [ ] **Step 5: Commit**

~~~text
docs: publish exact unaudited launch handoff
~~~

### Task 20: Build and sign the release candidate evidence package

**Files:**
- Create: release/evidence/<chainId>/<gitCommit>/manifest.json
- Create: release/evidence/<chainId>/<gitCommit>/security-review.json
- Create: release/evidence/<chainId>/<gitCommit>/release-summary.md
- Modify: LAUNCH-CHECKLIST.md

**Interfaces:**
- Produces candidate tag v1.0.0-rc.N after every gate is green.

- [ ] **Step 1: Run the whole release command**

~~~bash
./scripts/verify-release.sh
~~~

Expected: every named gate green, five fork tests executed, zero required skips and evidence hashes matching the current commit.

- [ ] **Step 2: Audit every approved-spec requirement**

Map each section 1 through 13 requirement to a contract line, test, deployment receipt, browser case, scanner receipt, runbook row or explicit Founder-only remaining input. Missing or indirect evidence is red.

- [ ] **Step 3: Generate and hash evidence**

Manifest includes tool versions, dependency commits and SHA-256 for every evidence file. Re-run validation after generation.

- [ ] **Step 4: Create the release candidate tag**

Create a signed v1.0.0-rc.N tag only if a signing identity is locally configured and no secret leaves the machine. Otherwise emit the exact unsigned preparation command for the Founder and leave tagging as a clearly identified Founder input.

- [ ] **Step 5: Stop before Mainnet**

Deliver the clean-clone command, testnet receipts, live one-hour refresh commands, exact capital budget, Founder input manifest and signing runbook. Do not broadcast, transfer real ETH, change DNS or claim regulatory/audit approval.

---

## Plan self-review

- Spec coverage: Tasks 1-20 cover product rules, fees, hook, trust model, vault math, Genesis, liquidity, UI, open source, Founder manifest, all launch gates, exclusions and launch-ready definition.
- Placeholder scan: execution requirements use exact files, interfaces, commands and pass/fail criteria; no deferred implementation marker is permitted.
- Type consistency: fixed arrays are uint256[5]; project fee is uint16 bps; route and capacity hashes are bytes32; chain/snapshot values are uint256; virtual asset and share offsets are each one base unit; the same eight-state enum and eight-contract list are used throughout.
- Dependency order: leaf contracts -> Vault -> Router -> Hook -> receipt/TWAP -> Genesis -> SeedEscrow -> deployment -> live routes -> off-chain systems -> website -> release -> testnet -> Founder handoff.
