#!/bin/bash
# Characterisation test for scripts/ha: every command and subcommand, run
# against a stub curl, a stub python3 (the WebSocket client) and a frozen
# date, must print, exit and send exactly what the reference transcripts in
# ha_cli/expected/ record. Those transcripts were taken from the single-file
# CLI deployed on the host before it was split into scripts/ha + scripts/ha.d/,
# so a refactor that changes behaviour shows up here as a diff. One intended
# change has been recorded since: the token reaches curl as a header file
# (`-H @<header-file>` plus its content), no longer on curl's argv. And one
# fix: the commands that must read a value with jq (config ID lookups,
# automation category/icon/rename) refuse to run without it, by name, instead
# of piping into a missing jq.
#
# Also checks that the case table covers every dispatcher arm, and that the
# entry point finds its modules through a symlink and from any directory.
# Needs jq (the CLI's main branch); the no-jq branch is recorded too.
# Run: scripts/tests/test_ha_cli_commands.sh

set -uo pipefail

SCRIPTS="$(cd "$(dirname "$0")/.." && pwd)"
HA="$SCRIPTS/ha"
DIR="$SCRIPTS/tests/ha_cli"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

PASS=0 FAIL=0
ok()  { PASS=$((PASS+1)); echo "  ok   — $1"; }
bad() { FAIL=$((FAIL+1)); echo "  FAIL — $1"; [[ -n ${2:-} ]] && echo "$2" | head -40 | sed 's/^/         /'; }

if ! command -v jq >/dev/null; then
    echo "FAIL — jq is not installed: half of this test cannot run" >&2
    exit 1
fi

echo "--- transcripts match the reference"
for mode in jq nojq; do
    bash "$DIR/record.sh" "$HA" "$mode" > "$TMP/$mode.txt" 2> "$TMP/$mode.err"
    if d=$(diff -u "$DIR/expected/$mode.txt" "$TMP/$mode.txt"); then
        ok "$mode: $(command grep -c '^=== ' "$TMP/$mode.txt") cases identical"
    else
        bad "$mode: transcript differs from expected/$mode.txt" "$d$(cat "$TMP/$mode.err")"
    fi
done

echo "--- no command reaches for a missing jq"
# A call to jq that skips the `command -v jq` / require_jq guard prints
# "jq: command not found" on every run, and the `echo ... | jq` that feeds it
# may also print "echo: write error: Broken pipe" depending on whether the
# shell had already given up on jq: a transcript that differs one run in a few.
# Refuse the first message, which is deterministic, rather than wait for the second.
if d=$(command grep -n -e 'jq: command not found' -e 'Broken pipe' "$TMP/nojq.txt"); then
    bad "nojq: an unguarded jq call" "$d"
else
    ok "nojq: every jq call is guarded"
fi

echo "--- the case table covers every command and subcommand"
# shellcheck disable=SC2329  # called by the sourced case table
t() { echo "${4:-} ${5:-}"; }
# Sourced from a function, not straight inside $( ): shellcheck 0.11.0 (the CI
# runner's) crashes in checkCmd on the bare form when cases.sh is also checked.
# shellcheck source=scripts/tests/ha_cli/cases.sh
load_cases() { source "$DIR/cases.sh"; }
covered=$(load_cases)
arms=$(sed -n 's/^    \([a-z][a-z|-]*\))$/\1/p' "$HA" | tr '|' '\n' | sort -u)
for cmd in $arms; do
    command grep -q -e "^$cmd " <<< "$covered" \
        && ok "command $cmd" || bad "command $cmd has no case"
    for sub in $(sed -n "s/^        \([a-z]*\))[[:space:]]*cmd_${cmd}_.*/\1/p" "$SCRIPTS"/ha.d/*.sh); do
        command grep -qx -e "$cmd $sub" <<< "$covered" \
            && ok "  $cmd $sub" || bad "  $cmd $sub has no case"
    done
done

echo "--- modules are found next to the real file, not next to the link"
mkdir -p "$TMP/bin" "$TMP/elsewhere"
ln -s "$HA" "$TMP/bin/ha"
out=$(cd "$TMP/elsewhere" && env -i PATH=/usr/bin:/bin HOME="$TMP" "$TMP/bin/ha" help 2>&1; echo "exit=$?")
[[ $out == *"Blueprints:"* && $out == *"exit=0" ]] && ok "help through a symlink, from another directory" \
    || bad "help through a symlink" "$out"

echo "--- a missing module is named, not a cryptic 'command not found'"
mkdir -p "$TMP/broken/ha.d"
cp "$HA" "$TMP/broken/ha"
cp "$SCRIPTS"/ha.d/*.sh "$TMP/broken/ha.d/"
rm "$TMP/broken/ha.d/scene.sh"
out=$(env -i PATH=/usr/bin:/bin HOME="$TMP" bash "$TMP/broken/ha" help 2>&1; echo "exit=$?")
[[ $out == *"missing module $TMP/broken/ha.d/scene.sh"* && $out == *"exit=1" ]] \
    && ok "refuses and names ha.d/scene.sh" || bad "missing module" "$out"

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
