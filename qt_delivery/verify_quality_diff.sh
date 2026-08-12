#!/usr/bin/env bash
set -euo pipefail

require_commit() {
  local revision=$1
  git rev-parse --verify --quiet "${revision}^{commit}" >/dev/null
}

case "${QUALITY_EVENT_NAME:?QUALITY_EVENT_NAME is required}" in
  pull_request)
    require_commit "${QUALITY_PR_BASE_SHA:?QUALITY_PR_BASE_SHA is required}"
    range_base=$(git merge-base "$QUALITY_PR_BASE_SHA" HEAD)
    ;;
  push)
    if [ "${QUALITY_PUSH_BEFORE_SHA:?QUALITY_PUSH_BEFORE_SHA is required}" = "0000000000000000000000000000000000000000" ]; then
      git check-ref-format --branch "${QUALITY_DEFAULT_BRANCH:?QUALITY_DEFAULT_BRANCH is required}" >/dev/null
      require_commit "origin/$QUALITY_DEFAULT_BRANCH"
      range_base=$(git merge-base "origin/$QUALITY_DEFAULT_BRANCH" HEAD)
    else
      if ! require_commit "$QUALITY_PUSH_BEFORE_SHA"; then
        git fetch --no-tags origin "$QUALITY_PUSH_BEFORE_SHA" || true
      fi
      if ! require_commit "$QUALITY_PUSH_BEFORE_SHA"; then
        printf '%s\n' 'Unable to resolve push before commit' >&2
        exit 1
      fi
      range_base=$QUALITY_PUSH_BEFORE_SHA
    fi
    ;;
  *)
    printf '%s\n' 'Unsupported quality diff event' >&2
    exit 1
    ;;
esac

git diff --check "$range_base" HEAD
