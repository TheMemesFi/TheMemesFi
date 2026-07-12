#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
contracts_root="$(cd "$project_root/.." && pwd)"
temporary_root="$(mktemp -d)"
trap 'rm -rf "$temporary_root"' EXIT

forge_identity="$(forge --version)"
cast_identity="$(cast --version)"
grep -Fx 'forge Version: 1.7.1' <<<"$forge_identity" >/dev/null
grep -Fx 'Commit SHA: 4072e48705af9d93e3c0f6e29e93b5e9a40caed8' <<<"$forge_identity" >/dev/null
grep -Fx 'cast Version: 1.7.1' <<<"$cast_identity" >/dev/null
grep -Fx 'Commit SHA: 4072e48705af9d93e3c0f6e29e93b5e9a40caed8' <<<"$cast_identity" >/dev/null

for clone_name in alpha much-longer-independent-path-beta; do
  clone_root="$temporary_root/$clone_name/contracts"
  mkdir -p "$clone_root/lib"
  rsync -a --exclude out --exclude cache --exclude broadcast \
    "$project_root/" "$clone_root/direct-rewards/"
  rsync -a "$contracts_root/lib/forge-std" "$clone_root/lib/"
  forge build --root "$clone_root/direct-rewards" >/dev/null
done

artifact_path="out/DirectBatchPayout.sol/DirectBatchPayout.json"
artifact_a="$temporary_root/alpha/contracts/direct-rewards/$artifact_path"
artifact_b="$temporary_root/much-longer-independent-path-beta/contracts/direct-rewards/$artifact_path"

creation_a="$(jq -r '.bytecode.object' "$artifact_a" | cast keccak)"
creation_b="$(jq -r '.bytecode.object' "$artifact_b" | cast keccak)"
runtime_a="$(jq -r '.deployedBytecode.object' "$artifact_a" | cast keccak)"
runtime_b="$(jq -r '.deployedBytecode.object' "$artifact_b" | cast keccak)"

test "$creation_a" = "$creation_b"
test "$runtime_a" = "$runtime_b"

printf 'reproducible creation=%s runtime=%s\n' "$creation_a" "$runtime_a"
