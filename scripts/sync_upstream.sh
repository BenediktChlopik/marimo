#!/usr/bin/env bash
# Merge marimo's main into the current branch of this fork.
#
#   scripts/sync_upstream.sh                 merge marimo-team/marimo main
#   scripts/sync_upstream.sh REPOSITORY REF  merge something else
#
# Generated files are never merged by hand: they are rebuilt from the merged
# code. On any other conflict the branch is left as it was.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

repository=${1:-https://github.com/marimo-team/marimo}
ref=${2:-main}
generated=(
  packages/openapi/api.yaml
  packages/openapi/src
  marimo/_schemas/generated
)

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Commit or stash your changes first." >&2
  exit 1
fi

git fetch "$repository" "$ref"
target=$(git rev-parse FETCH_HEAD)
if git merge-base --is-ancestor "$target" HEAD; then
  echo "Already up to date."
  exit 0
fi

give_up() {
  git merge --abort 2>/dev/null || git reset --hard ORIG_HEAD
  exit 1
}

git merge --no-ff --no-commit "$target" || true
if ! git rev-parse -q --verify MERGE_HEAD >/dev/null; then
  echo "The merge did not start." >&2
  exit 1
fi

git diff --name-only --diff-filter=U -- "${generated[@]}" |
  while read -r file; do
    git checkout --theirs -- "$file" && git add -- "$file"
  done || true

conflicts=$(git diff --name-only --diff-filter=U)
if [ -n "$conflicts" ]; then
  printf 'Conflicts to resolve by hand:\n%s\n' "$conflicts" |
    tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}" >&2
  give_up
fi

rebuild() {
  local python=(uv run --no-project --isolated --python=3.12 --with-editable .)
  local api
  api=$(mktemp)
  "${python[@]}" marimo development openapi >"$api" &&
    cp "$api" packages/openapi/api.yaml &&
    "${python[@]}" python scripts/generate_schemas.py &&
    pnpm install --frozen-lockfile &&
    pnpm --dir packages/openapi run codegen
}
if ! rebuild; then
  echo "The merged code cannot rebuild the generated files." >&2
  give_up
fi

git add -- "${generated[@]}"
git commit --no-edit
