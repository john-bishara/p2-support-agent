#!/usr/bin/env bash
# Secret scan on staged files only. Never runs tests.
# Installed with: cp scripts/pre-commit.sh .git/hooks/pre-commit
set -euo pipefail
files=$(git diff --cached --name-only --diff-filter=ACM)
if [ -z "$files" ]; then
  exit 0
fi
# shellcheck disable=SC2086
uv run --project api python -m detect_secrets.pre_commit_hook --baseline .secrets.baseline $files
