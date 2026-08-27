#!/usr/bin/env bash
# Routing tests for the `retag` wrapper.
#
# These assert which subcommand a given invocation resolves to, without
# running the real command. RETAG_DRY_ECHO makes the wrapper print its
# resolved argv instead of exec'ing, so the test never touches Spotify,
# the filesystem, or the user's library.
set -uo pipefail
cd "$(dirname "$0")/.."

FAILURES=0
check() {
  local desc="$1" expected="$2"; shift 2
  local actual
  actual="$(RETAG_DRY_ECHO=1 ./retag "$@" 2>/dev/null)"
  if [ "$actual" = "$expected" ]; then
    echo "  ok    $desc"
  else
    echo "  FAIL  $desc"
    echo "        expected: $expected"
    echo "        actual:   $actual"
    FAILURES=$((FAILURES + 1))
  fi
}

echo "retag wrapper routing:"
# The regression this unit exists for: --dry used to rewrite ANY subcommand to
# `plan`, so `split` fell through as a positional folder argument and died with
# "Not a directory: split".
check "split --dry reaches split"        "split --dry"        split --dry
check "split reaches split"              "split"              split
check "apply --dry previews apply"       "apply --dry"        apply --dry
check "apply stays apply"                "apply"              apply
check "no subcommand defaults to plan"   "plan"               
check "plan --dry stays plan, no flag"   "plan"               plan --dry
check "-n is an alias for --dry"         "apply --dry"        apply -n
check "login ignores --dry"              "login"              login --dry
check "apply keeps its own flags"        "apply --include-review --dry" apply --include-review --dry

if [ "$FAILURES" -eq 0 ]; then
  echo "all wrapper routing tests passed"
else
  echo "$FAILURES wrapper routing test(s) failed"
  exit 1
fi
