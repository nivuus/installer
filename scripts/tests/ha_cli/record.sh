#!/bin/bash
# Record what an `ha` CLI does for every case in cases.sh: exit code, stdout,
# stderr and every request it would have sent (stub curl and stub python3 log
# them), as one plain-text transcript on stdout.
#
#   record.sh <path to ha> jq|nojq
#
# `nojq` runs the same cases with jq hidden from PATH, since nearly every
# command has a second branch for that case. Used by test_ha_cli_commands.sh
# against the expected/ transcripts; regenerate those only from a version
# whose behaviour is the reference.

set -uo pipefail
# The case headers quote arguments with printf %q, whose output depends on the
# locale: pin it, or a UTF-8 runner and a C one disagree on the same bytes.
export LC_ALL=C

HA=$1 MODE=$2
HERE="$(cd "$(dirname "$0")" && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

command -v jq >/dev/null || { echo "record.sh: jq is required (the jq pass is half the test)" >&2; exit 2; }

case "$MODE" in
    jq)   SYSPATH=/usr/bin:/bin ;;
    nojq) # Every tool of /usr/bin but jq, so `command -v jq` fails in the CLI.
          mkdir -p "$TMP/sys"
          for f in /usr/bin/* /bin/*; do
              b=${f##*/}
              [[ $b == jq || -e $TMP/sys/$b ]] || ln -s "$f" "$TMP/sys/$b"
          done
          SYSPATH=$TMP/sys ;;
    *)    echo "usage: record.sh <ha> jq|nojq" >&2; exit 2 ;;
esac

# The case files: a relative path, so the transcript does not carry $TMP.
mkdir -p "$TMP/work"
printf '{"alias": "From a file", "sequence": []}\n' > "$TMP/work/config.json"

# Escape codes made visible; bash's own errors ("<file>: line <n>: ...") lose
# the file and line, which a split into modules changes by construction.
render() { sed -E -e 's/\x1b/^[/g' -e 's#^[^ ]+: line [0-9]+: #<script>: line <n>: #'; }

# t <name> <env: "-" or K=V;K=V> <stdin: "-" for none, else the literal text> <args...>
t() {
    local name=$1 envspec=$2 input=$3; shift 3
    local -a extra=()
    [[ $envspec != - ]] && IFS=';' read -ra extra <<< "$envspec"
    : > "$TMP/log"
    (
        cd "$TMP/work" || exit 99
        if [[ $input == - ]]; then exec < /dev/null; else exec <<< "$input"; fi
        env -i PATH="$HERE/stubs:$SYSPATH" HOME=/nonexistent/home TERM=dumb \
            HA_TOKEN=test-token HA_URL=http://ha.test:8123 \
            STUB_LOG="$TMP/log" STUB_FIXTURES="$HERE/fixtures" "${extra[@]}" \
            bash "$HA" "$@" > "$TMP/out" 2> "$TMP/err"
    )
    local rc=$?
    printf '=== %s:' "$name"; printf ' %q' "$@"; echo
    [[ $envspec != - ]] && echo "--- env $envspec"
    [[ $input != - ]] && echo "--- stdin $input"
    echo "--- exit $rc"
    echo "--- stdout"; render < "$TMP/out"
    echo "--- stderr"; render < "$TMP/err"
    echo "--- requests"; cat "$TMP/log"
    echo
}

# shellcheck source=scripts/tests/ha_cli/cases.sh
source "$HERE/cases.sh"
