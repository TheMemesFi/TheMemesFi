#!/usr/bin/env bash
set -euo pipefail

repository_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$repository_root"

python3 scripts/validate_dependencies.py \
  --lock dependencies.lock.json \
  --root contracts/lib

(
  cd contracts
  forge fmt --check
  forge build
  forge test
)
