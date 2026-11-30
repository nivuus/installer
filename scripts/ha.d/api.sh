# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Transport: REST calls through curl, WebSocket calls through Python and aiohttp.
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Helper function to make API calls
api_call() {
    local method="$1"
    local endpoint="$2"
    local data="${3:-}"

    local url="${HA_URL}${endpoint}"
    local args=(
        -s
        --connect-timeout 5
        --max-time 30
        -X "$method"
        -H "Content-Type: application/json"
        -w '\n%{http_code}'
    )

    if [[ -n "$data" ]]; then
        args+=(-d "$data")
    fi

    # Make the call, discard stderr to avoid mixing curl errors with response
    # Use || true to prevent set -e from exiting on curl failure
    local raw_response
    # The token reaches curl as a header file (`-H @file`, curl >= 7.55),
    # never in its argv, which any local user can read in /proc/<pid>/cmdline.
    # printf is a builtin, so it does not expose the token either. The process
    # substitution must sit on this line: its descriptor only lives for the
    # duration of the command it appears in.
    raw_response=$(curl -H @<(printf 'Authorization: Bearer %s\n' "$HA_TOKEN") \
        "${args[@]}" "$url" 2>/dev/null) || true

    # Extract HTTP status code (last line) and body (everything before)
    local http_code body
    http_code=$(echo "$raw_response" | tail -n1)
    body=$(echo "$raw_response" | sed '$d')

    # If curl failed to connect, http_code will be 000 or empty
    if [[ "$http_code" == "000" || -z "$http_code" ]]; then
        echo -e "${RED}Error: Failed to connect to Home Assistant at ${url}${NC}" >&2
        return 1
    fi

    if [[ "$http_code" -ge 400 ]] 2>/dev/null; then
        echo -e "${RED}Error: HTTP ${http_code} from ${endpoint}${NC}" >&2
        if command -v jq &> /dev/null && echo "$body" | jq . &>/dev/null; then
            echo "$body" | jq . >&2
        else
            echo "$body" >&2
        fi
        return 1
    fi

    # Format JSON output if jq is available
    if command -v jq &> /dev/null && [[ -n "$body" ]]; then
        echo "$body" | jq . 2>/dev/null || echo "$body"
    else
        echo "$body"
    fi
}

# Helper function to make WebSocket API calls (for Lovelace, etc.)
ws_call() {
    local ws_type="$1"
    local ws_data="${2:-}"

    # Convert http(s) URL to ws(s) URL
    local ws_url="${HA_URL/http:/ws:}"
    ws_url="${ws_url/https:/wss:}"
    ws_url="${ws_url}/api/websocket"

    local result
    result=$(WS_URL="$ws_url" WS_TOKEN="$HA_TOKEN" WS_TYPE="$ws_type" WS_DATA="$ws_data" python3 << 'PYEOF'
import asyncio, json, os, sys

async def main():
    import aiohttp
    ws_url = os.environ["WS_URL"]
    token = os.environ["WS_TOKEN"]
    ws_type = os.environ["WS_TYPE"]
    ws_data = os.environ.get("WS_DATA", "")

    try:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(ws_url, timeout=10) as ws:
                msg = await asyncio.wait_for(ws.receive_json(), timeout=5)
                if msg.get("type") != "auth_required":
                    print(f"Unexpected message: {msg.get('type')}", file=sys.stderr)
                    sys.exit(1)

                await ws.send_json({"type": "auth", "access_token": token})
                msg = await asyncio.wait_for(ws.receive_json(), timeout=5)
                if msg.get("type") != "auth_ok":
                    print(f"Auth failed: {msg.get('message', 'unknown error')}", file=sys.stderr)
                    sys.exit(1)

                cmd = {"id": 1, "type": ws_type}
                if ws_data:
                    cmd.update(json.loads(ws_data))
                await ws.send_json(cmd)

                msg = await asyncio.wait_for(ws.receive_json(), timeout=30)
                if msg.get("success"):
                    print(json.dumps(msg.get("result")))
                else:
                    err = msg.get("error", {})
                    print(f"Error: {err.get('message', json.dumps(err))}", file=sys.stderr)
                    sys.exit(1)
    except aiohttp.ClientError as e:
        print(f"Connection error: {e}", file=sys.stderr)
        sys.exit(1)
    except asyncio.TimeoutError:
        print("WebSocket timeout", file=sys.stderr)
        sys.exit(1)

asyncio.run(main())
PYEOF
    ) || {
        echo -e "${RED}Error: WebSocket call failed for '${ws_type}'${NC}" >&2
        return 1
    }

    # Format JSON output if jq is available (skip null results)
    if [[ -n "$result" && "$result" != "null" ]]; then
        if command -v jq &> /dev/null; then
            echo "$result" | jq . 2>/dev/null || echo "$result"
        else
            echo "$result"
        fi
    fi
}
