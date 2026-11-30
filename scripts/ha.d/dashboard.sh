# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Lovelace dashboards (WebSocket only).
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Command: dashboard
cmd_dashboard() {
    if [[ $# -eq 0 ]]; then
        echo -e "${RED}Error: Subcommand required${NC}" >&2
        echo "Usage: ha dashboard <list|get|set|delete> [args...]" >&2
        echo "" >&2
        echo "Subcommands:" >&2
        echo "  list                        List all dashboards" >&2
        echo "  get [url_path]              Get dashboard config (default if omitted)" >&2
        echo "  set <url_path> <file|->     Update dashboard from file or stdin" >&2
        echo "  delete <url_path> [-y]      Delete a dashboard" >&2
        return 1
    fi

    local subcmd="$1"
    shift

    case "$subcmd" in
        list)   cmd_dashboard_list "$@" ;;
        get)    cmd_dashboard_get "$@" ;;
        set)    cmd_dashboard_set "$@" ;;
        delete) cmd_dashboard_delete "$@" ;;
        *)
            echo -e "${RED}Error: Unknown dashboard subcommand '${subcmd}'${NC}" >&2
            return 1
            ;;
    esac
}

cmd_dashboard_list() {
    local raw
    raw=$(ws_call "lovelace/dashboards/list") || return 1

    if command -v jq &> /dev/null; then
        echo -e "${GREEN}Lovelace Dashboards${NC}"
        echo ""
        printf "%-25s %-25s %-12s %-10s %-8s\n" "URL_PATH" "TITLE" "MODE" "SIDEBAR" "ADMIN"
        printf "%-25s %-25s %-12s %-10s %-8s\n" "--------" "-----" "----" "-------" "-----"
        echo "$raw" | jq -r '.[] | [
            (.url_path // "—"),
            (.title // "—"),
            (.mode // "storage"),
            (if .show_in_sidebar then "yes" else "no" end),
            (if .require_admin then "yes" else "no" end)
        ] | @tsv' | while IFS=$'\t' read -r url title mode sidebar admin; do
            printf "%-25s %-25s %-12s %-10s %-8s\n" "$url" "$title" "$mode" "$sidebar" "$admin"
        done
    else
        echo "$raw"
    fi
}

cmd_dashboard_get() {
    local url_path="${1:-}"
    local data=""

    if [[ -n "$url_path" ]]; then
        if command -v jq &> /dev/null; then
            data=$(jq -n --arg u "$url_path" '{url_path: $u}')
        else
            data="{\"url_path\": \"${url_path}\"}"
        fi
    fi

    ws_call "lovelace/config" "$data"
}

cmd_dashboard_set() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: url_path and file required${NC}" >&2
        echo "Usage: ha dashboard set <url_path> <file|->  (use - for stdin)" >&2
        return 1
    fi

    local url_path="$1"
    local file="$2"
    local config_json

    if [[ "$file" == "-" ]]; then
        config_json=$(cat)
    elif [[ -f "$file" ]]; then
        config_json=$(cat "$file")
    else
        echo -e "${RED}Error: File not found: ${file}${NC}" >&2
        return 1
    fi

    # Validate JSON
    if command -v jq &> /dev/null; then
        if ! echo "$config_json" | jq . &>/dev/null; then
            echo -e "${RED}Error: Invalid JSON input${NC}" >&2
            return 1
        fi
    fi

    local data
    if command -v jq &> /dev/null; then
        data=$(jq -n --arg u "$url_path" --argjson c "$config_json" '{url_path: $u, config: $c}')
    else
        data="{\"url_path\": \"${url_path}\", \"config\": ${config_json}}"
    fi

    ws_call "lovelace/config/save" "$data"
    echo -e "${GREEN}Dashboard '${url_path}' updated successfully${NC}"
}

cmd_dashboard_delete() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: url_path required${NC}" >&2
        echo "Usage: ha dashboard delete <url_path> [-y]" >&2
        return 1
    fi

    local url_path="$1"
    local skip_confirm="${2:-}"

    if [[ "$skip_confirm" != "-y" ]]; then
        echo -e "${YELLOW}Delete dashboard '${url_path}'? This cannot be undone.${NC}"
        read -rp "Type 'yes' to confirm: " answer
        if [[ "$answer" != "yes" ]]; then
            echo "Cancelled."
            return 0
        fi
    fi

    local data
    if command -v jq &> /dev/null; then
        data=$(jq -n --arg u "$url_path" '{url_path: $u}')
    else
        data="{\"url_path\": \"${url_path}\"}"
    fi

    ws_call "lovelace/config/delete" "$data"
    echo -e "${GREEN}Dashboard '${url_path}' deleted${NC}"
}
