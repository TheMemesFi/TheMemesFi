# Deployment receipts

Task 10 only prepares and verifies deployments. It never reads a key and never broadcasts.

## Receipt states

- `dry-run` + `reconstructed-preview`: local preview; `blockContext.kind` is `simulation`.
- `dry-run` + `reconstructed-final`: clean-commit Source-A reconstruction, ready for the separately gated broadcast task.
- `local-rehearsal`: the exact 24-transaction plan was executed and verified on a loopback Anvil fork. This is test evidence, never production proof.
- `untrusted-rpc-archive`: the public RPC returned a self-consistent deployment archive, but no independent checkpoint binds it to canonical chain state.

There is deliberately no `finalized` status yet. Task 18 must add a version-bound quote service proof and independent canonical-chain checkpoint first. `routeCandidate.snapshotBlock` always identifies the Task-11 route snapshot; evidence uses the later successful factory-seal block as `blockContext`.

## Public wallet receipt

The Task-10 schema can never become the wallet's live configuration: its quote
service remains structurally `pending-task18`. After the real rehearsal and
source verification, the operator prepares a non-public
`metf.phase0.public-deployment-candidate`. Only the protected launch gate may
transform that exact candidate into `metf.phase0.public-deployment` /
`verified-live`; the final receipt additionally content-addresses the gate
attestation. Both bind the Task-10 receipt, solc build-info, canonical state,
8/8 source verification, quote-service artifact, exact five routes, QuoterV2,
v2/v3 infrastructure and gas policy.

Validate that final projection offline before placing it at the website receipt
URL:

```bash
python3 scripts/validate_public_deployment.py deployments/public/46630.json
```

Missing, unattested, placeholder, fixture, hash-drifted or extended evidence
fails closed. This command does not perform RPC calls or broadcast transactions.

Before publishing the downloaded workflow artifact, independently verify both
subjects with the included bundle and exact workflow identity (replace the
placeholders with the release repository and commit):

```bash
gh attestation verify deployments/public/46630.json \
  --repo OWNER/REPOSITORY \
  --signer-workflow OWNER/REPOSITORY/.github/workflows/verify-public-launch.yml \
  --source-digest COMMIT --signer-digest COMMIT \
  --bundle PATH/TO/BUNDLE
```

The browser enforces the final receipt shape and its content-addressed launch
reference, but it is not a Sigstore verifier. Publication must therefore use
only the workflow artifact that passes the command above.

## Preview and Source-A attestation

```bash
python3 contracts/script/deployment_receipt.py attest \
  --core deployments/.tmp/4663-core.json \
  --build-info contracts/out-task10-runtime/build-info/<id>.json \
  --output deployments/.tmp/4663-preview.json \
  --preview
```

Omit `--preview` only on a clean committed tree after the core receipt was generated with matching `SOURCE_COMMIT` and `SOURCE_CONTRACTS_TREE`. This creates a source-final dry-run receipt; it still does not claim an on-chain deployment.

## Read-only finalization evidence

After the separately approved broadcaster has executed the exact plan, provide its 24 transaction hashes in order:

```json
{"schemaVersion":1,"transactionHashes":["0x...", "0x..."]}
```

Capture immutable request/response evidence with read-only JSON-RPC calls:

```bash
python3 contracts/script/deployment_receipt.py capture-finalization \
  --receipt deployments/4663/source-final.json \
  --tx-hashes deployments/4663/transaction-hashes.json \
  --rpc-url https://rpc.mainnet.chain.robinhood.com \
  --verification-block-hash 0x... \
  --build-info contracts/out-task10-runtime/build-info/<id>.json \
  --output deployments/4663/rpc-archive.json
```

The archive accepts only the two public Robinhood RPC origins. URLs containing userinfo, API keys, query parameters, or fragments are rejected and never serialized.

Then finalize entirely offline:

```bash
python3 contracts/script/deployment_receipt.py finalize \
  --receipt deployments/4663/source-final.json \
  --rpc-archive deployments/4663/rpc-archive.json \
  --build-info contracts/out-task10-runtime/build-info/<id>.json \
  --output deployments/4663/final.json
```

The validator first recompiles Source A and independently reconstructs all constructor arguments and transaction payloads. It then replays archived `eth_getTransactionByHash`, `eth_getTransactionReceipt`, `eth_getBlockByHash`, and `eth_getCode` responses. It checks successful consecutive signer nonces, factory creation, every `deployCreate`/`deployCreate2` initcode and salt, all setup ABI calls, sealing, block headers, and exact runtime bytes. A remote archive remains `untrusted-rpc-archive`; explorer links and the quote service remain `pending-task18`.

The full local rehearsal gate executes all 24 real transactions on the pinned Robinhood fork, captures them, materializes a `local-rehearsal` receipt, and runs the Solidity verifier against the live fork:

```bash
cd contracts/script
RUN_TASK10_ANVIL_E2E=true python3 -m unittest -v test_deployment_anvil_e2e.py
```

For a machine-readable execution artifact, or to append lifecycle transactions on the same live state, use the reusable context API:

```python
from anvil_deployment_rehearsal import LocalAnvilDeployment

with LocalAnvilDeployment(receipt, build_info, repo_root=repo, output_path=output) as session:
    run_lifecycle(session.rpc_url, session.artifact["lifecycleContinuation"]["roles"])
```

For deployment-only collection, the same implementation is available as a CLI:

```bash
python3 contracts/script/anvil_deployment_rehearsal.py \
  --receipt deployments/.tmp/4663-preview.json \
  --build-info contracts/out-task10-runtime/build-info/<id>.json \
  --output deployments/.tmp/4663-anvil-execution.json
```

Its schema is `deployments/anvil-execution.schema.json`. The artifact contains the signer start/final nonce, 24 exact transactions without a caller-supplied gas field, mined receipts, two ordered `setupRecords` for local impersonation/balance setup, and exactly 145 deployment records: one `eth_chainId`, then `eth_estimateGas`, `eth_sendTransaction`, `eth_getTransactionReceipt`, `eth_getRawTransactionByHash`, `eth_getTransactionByHash` and `eth_getBlockByHash` for each transaction. Every record binds the exact request and response JSON with SHA-256. The raw transactions are explicitly the zero-signature form produced by local Anvil impersonation, never Founder-signed evidence. The artifact is always labeled `local-anvil-rehearsal` and is never remote-inclusion evidence.
