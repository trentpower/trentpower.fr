#!/usr/bin/env bash
# Run OSV Scanner once per exact dependency lock so unsupported or skipped
# manifests fail the SCA job instead of disappearing inside recursive discovery.

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="${SCA_REPO_ROOT:-$(cd "$script_dir/../.." && pwd)}"
scanner="${SCA_OSV_SCANNER:-osv-scanner}"
config="$repo_root/osv-scanner.toml"

required_paths=(
  "$repo_root/package.json"
  "$repo_root/package-lock.json"
  "$repo_root/tools/requirements.txt"
  "$repo_root/tools/score-ledger/requirements.txt"
  "$config"
)
for required_path in "${required_paths[@]}"; do
  if [[ ! -f "$required_path" ]]; then
    echo "error: required dependency manifest missing: ${required_path#"$repo_root"/}" >&2
    exit 1
  fi
done

if ! command -v "$scanner" >/dev/null 2>&1; then
  echo "error: OSV Scanner executable not found: $scanner" >&2
  exit 1
fi

shopt -s nullglob
ci_inputs=("$repo_root"/.github/requirements/*.in)
ci_locks=("$repo_root"/.github/requirements/*.txt)
if ((${#ci_inputs[@]} == 0 || ${#ci_locks[@]} == 0)); then
  echo "error: required .github/requirements input or lock files are missing" >&2
  exit 1
fi

for ci_input in "${ci_inputs[@]}"; do
  ci_lock="${ci_input%.in}.txt"
  if [[ ! -f "$ci_lock" ]]; then
    echo "error: compiled lock missing for ${ci_input#"$repo_root"/}" >&2
    exit 1
  fi
done
for ci_lock in "${ci_locks[@]}"; do
  ci_input="${ci_lock%.txt}.in"
  if [[ ! -f "$ci_input" ]]; then
    echo "error: source input missing for ${ci_lock#"$repo_root"/}" >&2
    exit 1
  fi
done

mapfile -d '' -t tool_locks < <(
  find "$repo_root/tools" -type f -name requirements.txt -print0 | sort -z
)
if ((${#tool_locks[@]} == 0)); then
  echo "error: no tool requirements manifests found" >&2
  exit 1
fi

scan_root="$(mktemp -d "${TMPDIR:-/tmp}/trentpower-sca.XXXXXX")"
trap 'rm -rf "$scan_root"' EXIT

scan_lock() {
  local lock_path="$1"
  local display_path="$2"
  echo "SCA scan: $display_path"
  "$scanner" scan source --config="$config" --lockfile="$lock_path"
}

scanned=0
scan_lock "$repo_root/package-lock.json" "package-lock.json"
((scanned += 1))

for tool_lock in "${tool_locks[@]}"; do
  scan_lock "$tool_lock" "${tool_lock#"$repo_root"/}"
  ((scanned += 1))
done

for ci_lock in "${ci_locks[@]}"; do
  lock_name="$(basename "$ci_lock" .txt)"
  normalized_dir="$scan_root/$lock_name"
  normalized_lock="$normalized_dir/requirements.txt"
  mkdir -p "$normalized_dir"
  cp -- "$ci_lock" "$normalized_lock"
  if ! cmp -s -- "$ci_lock" "$normalized_lock"; then
    echo "error: temporary lock differs from ${ci_lock#"$repo_root"/}" >&2
    exit 1
  fi
  scan_lock "$normalized_lock" ".github/requirements/$lock_name.txt"
  ((scanned += 1))
done

expected=$((1 + ${#tool_locks[@]} + ${#ci_locks[@]}))
if ((scanned != expected)); then
  echo "error: scanned $scanned of $expected required dependency locks" >&2
  exit 1
fi
echo "SCA manifest coverage: $scanned/$expected locks scanned"
