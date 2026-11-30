#!/bin/bash
# Tests for scripts/ha: where the Home Assistant token comes from.
#
# scripts/ha is installed world-readable in /usr/local/bin, so it must never
# carry a token of its own: the token comes from HA_TOKEN or from the caller's
# config file, which must be mode 600, and without either the script refuses
# to call Home Assistant at all. A stub curl on PATH records what would have
# been sent. Run: scripts/tests/test_ha_cli_token.sh

set -uo pipefail

HA="$(cd "$(dirname "$0")/.." && pwd)/ha"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# Stub curl: record the arguments in $CURL_LOG and, the way the real curl
# reads them, the content of every header file handed with `-H @file` in
# $CURL_LOG.headers; answer an empty JSON object.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/curl" <<'EOF'
#!/bin/bash
printf '%s\n' "$@" > "$CURL_LOG"
: > "$CURL_LOG.headers"
prev=""
for a in "$@"; do
    if [[ "$prev" == "-H" && "$a" == @* ]]; then cat "${a#@}" >> "$CURL_LOG.headers"; fi
    prev="$a"
done
echo '{}'
EOF
# Stub python3, ws_call's WebSocket client: record that it ran.
cat > "$TMP/bin/python3" <<'PY'
#!/bin/bash
echo "python3 WS_TYPE=$WS_TYPE" > "$CURL_LOG"
echo null
PY
chmod 755 "$TMP/bin/curl" "$TMP/bin/python3"

PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); echo "  ok   — $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  FAIL — $1"; echo "         got: $2"; }
check() { # description, expected-substring, actual
    case "$3" in *"$2"*) ok "$1" ;; *) bad "$1" "$3" ;; esac
}
check_absent() {
    case "$3" in *"$2"*) bad "$1" "$3" ;; *) ok "$1" ;; esac
}

# run <home-dir> [VAR=value...] : run `ha config` with a clean environment.
run() {
    local home="$1"; shift
    rm -f "$TMP/curl.log" "$TMP/curl.log.headers"
    env -i PATH="$TMP/bin:/usr/bin:/bin" HOME="$home" CURL_LOG="$TMP/curl.log" \
        "$@" bash "$HA" config 2>&1
    echo "exit=$?"
}
# What curl would send: its argv, then the headers it read from files.
sent() { cat "$TMP/curl.log" "$TMP/curl.log.headers" 2>/dev/null || echo "<curl not called>"; }
# curl's argv alone: readable by every local user in /proc/<pid>/cmdline.
argv() { cat "$TMP/curl.log" 2>/dev/null || echo "<curl not called>"; }

echo "--- the script carries no token of its own"
check_absent "no JWT in the script" "eyJ" "$(cat "$HA")"

echo "--- no token anywhere: refuse before any request"
mkdir -p "$TMP/empty"
out=$(run "$TMP/empty")
check "exits 1" "exit=1" "$out"
check "names the config file" "$TMP/empty/.config/nivuus/ha.conf" "$out"
check "curl never called" "<curl not called>" "$(sent)"

echo "--- a WebSocket command without a token: refused as well"
rm -f "$TMP/curl.log"
out=$(env -i PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/empty" CURL_LOG="$TMP/curl.log" \
    bash "$HA" dashboard list 2>&1; echo "exit=$?")
check "exits 1" "exit=1" "$out"
check "says the token is missing" "token not configured" "$out"
check "neither curl nor python3 called" "<curl not called>" "$(sent)"

echo "--- help needs no token"
rm -f "$TMP/curl.log"
out=$(env -i PATH="$TMP/bin:/usr/bin:/bin" HOME="$TMP/empty" CURL_LOG="$TMP/curl.log" \
    bash "$HA" --help 2>&1; echo "exit=$?")
check "exits 0" "exit=0" "$out"
check "reports the token as not set" "not set" "$out"
check "curl never called" "<curl not called>" "$(sent)"

echo "--- token from the environment"
out=$(run "$TMP/empty" HA_TOKEN=token-from-env)
check "exits 0" "exit=0" "$out"
check "sends the env token" "Authorization: Bearer token-from-env" "$(sent)"
check_absent "keeps the token off curl's command line" "token-from-env" "$(argv)"

echo "--- token from a mode 600 config file"
mkdir -p "$TMP/conf/.config/nivuus"
CONF="$TMP/conf/.config/nivuus/ha.conf"
printf 'HA_TOKEN="token-from-conf"\nHA_URL="http://ha.test:8123"\n' > "$CONF"
chmod 600 "$CONF"
out=$(run "$TMP/conf")
check "exits 0" "exit=0" "$out"
check "sends the config token" "Authorization: Bearer token-from-conf" "$(sent)"
check "uses the config URL" "http://ha.test:8123/api/config" "$(sent)"
check_absent "keeps the config token off curl's command line" "token-from-conf" "$(argv)"

echo "--- config reached through a symlink: the target's mode decides"
mkdir -p "$TMP/link/.config/nivuus"
ln -s "$CONF" "$TMP/link/.config/nivuus/ha.conf"
out=$(run "$TMP/link")
check "exits 0" "exit=0" "$out"
check "sends the config token" "Authorization: Bearer token-from-conf" "$(sent)"

echo "--- config file readable by others: refuse it"
chmod 644 "$CONF"
out=$(run "$TMP/conf")
check "exits 1" "exit=1" "$out"
check "says the mode must be 600" "mode 600" "$out"
check "curl never called" "<curl not called>" "$(sent)"

echo "--- config file readable by the group: refuse it"
chmod 640 "$CONF"
out=$(run "$TMP/conf")
check "exits 1" "exit=1" "$out"
check "curl never called" "<curl not called>" "$(sent)"

echo
echo "$PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
