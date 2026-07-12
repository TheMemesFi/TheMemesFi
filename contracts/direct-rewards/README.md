# DirectBatchPayout

Small, immutable helper for direct ERC-20 reward pushes. It never holds the payout
token: every successful transfer goes straight from `msg.sender` to the holder through
`transferFrom`.

## Security boundary

- no owner, admin, proxy, upgrade, sweep, rescue, arbitrary call or payable receiver;
- maximum 32 recipients per transaction;
- cycle ID zero is reserved and rejected;
- recipients must be nonzero, unique and sorted by ascending address;
- amounts must be nonzero;
- replay key binds chain, deployed contract, sender, cycle, token, recipients and amounts;
- every recipient must receive the exact requested balance delta, so taxed or
  deflationary payout tokens fail closed;
- standard ERC-20 boolean returns and legacy no-return transfers are supported;
- a caller can only spend its own allowance because `transferFrom` always uses
  `msg.sender` as the source.

The contract does **not** prove holder eligibility or calculate amounts. The offchain
bot remains trusted for the snapshot and payout plan. A changed payload has a different
batch ID, so restart safety also requires the bot's durable cycle journal.

Never transfer tokens directly to this contract. It intentionally has no recovery
function, so unsolicited assets cannot be retrieved.

## Verify locally

```sh
cd contracts/direct-rewards
forge test
bash script/check-reproducible-build.sh
```

The Foundry profile runs every fuzz test with 10,000 cases and the stateful invariant
suite with 256 runs at depth 128. The test suite also holds a measured full 32-recipient
batch below a 1.2 million gas ceiling using a plain ERC-20 mock. The reproducibility
check rebuilds under two different absolute paths and requires identical creation and
runtime bytecode.

## Rehearse all ten Robinhood routes on a local fork

The opt-in fork test pins Robinhood Mainnet block `7,862,227`, locally funds a fake
operator, quotes and buys `0.001 WETH` through each configured v2/v3/v4 route, pushes
an exact portion through `DirectBatchPayout`, and reverse-swaps a remaining portion.
It checks the pinned infrastructure code hashes and pool identities and never signs or
broadcasts a Mainnet transaction.

```sh
cd contracts/direct-rewards
ROBINHOOD_MAINNET_RPC="https://your-archive-rpc.example" \
  forge test --match-path 'test/fork/RobinhoodTenRoutesFork.t.sol' -vv
```

Without `ROBINHOOD_MAINNET_RPC`, the fork test is explicitly skipped so the default
suite remains hermetic. Use a trusted archive-capable Robinhood Mainnet RPC; this test
does not authorize Mainnet live signing or replace the fresh admission gates.

## Prepare deterministic deployment evidence

Build and print the exact creation bytecode, bytecode hashes, runtime size, source hash,
compiler/settings hashes and unsigned manifests for Robinhood Mainnet `4663` and
Testnet `46630`:

```sh
cd contracts/direct-rewards
forge clean
forge build
forge script script/BuildDeploymentManifest.s.sol:BuildDeploymentManifest
```

The script never reads a private key, never calls `startBroadcast`, never signs and
never sends a transaction. Each manifest has `from: null`, `to: null`, no nonce or
signature, empty constructor arguments (`0x`) and a chain-bound creation transaction.
Only the relative source identifier `src/DirectBatchPayout.sol` is emitted; machine-
local paths are excluded and tested.

Deployment is a later manual handoff, not part of this command. After all release,
security, operations and legal gates pass, the designated Founder/operator must:

1. independently compare the printed source, compiler-profile, settings, creation-code
   and runtime hashes with a clean build;
2. select the intended chain and independently simulate the unsigned creation call;
3. review chain, sender, nonce, value, gas cap and creation data in the signing wallet;
4. sign and broadcast the deployment personally from the approved wallet; and
5. wait for finality, fetch deployed runtime code from two RPCs, and require its
   `keccak256` and byte length to match the printed runtime evidence before configuring
   the bot or approving any token.

Never append constructor arguments: `DirectBatchPayout` has no constructor parameters.
No deployment address or successful Mainnet/Testnet deployment is claimed by this
repository-only preparation.
