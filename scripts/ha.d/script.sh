# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Scripts (REST, plus WebSocket for traces).
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Command: script
cmd_script() {
    if [[ $# -eq 0 ]]; then
        echo -e "${RED}Error: Subcommand required${NC}" >&2
        echo "Usage: ha script <list|get|trigger|edit|create|delete|trace|reload> [args...]" >&2
        echo "" >&2
        echo "Subcommands:" >&2
        echo "  list                              List all scripts" >&2
        echo "  get <entity_id>                   Get script configuration" >&2
        echo "  trigger <entity_id>               Trigger/run a script" >&2
        echo "  edit <entity_id> <file|->         Update script from file or stdin" >&2
        echo "  create <script_id> <file|->       Create a new script" >&2
        echo "  delete <entity_id> [-y]           Delete a script" >&2
        echo "  trace <entity_id>                 View recent execution traces" >&2
        echo "  reload                            Reload YAML scripts" >&2
        return 1
    fi

    local subcmd="$1"
    shift

    case "$subcmd" in
        list)    cmd_script_list "$@" ;;
        get)     cmd_script_get "$@" ;;
        trigger) cmd_script_trigger "$@" ;;
        edit)    cmd_script_edit "$@" ;;
        create)  cmd_script_create "$@" ;;
        delete)  cmd_script_delete "$@" ;;
        trace)   cmd_script_trace "$@" ;;
        reload)  cmd_script_reload "$@" ;;
        *)
            echo -e "${RED}Error: Unknown script subcommand '${subcmd}'${NC}" >&2
            return 1
            ;;
    esac
}

cmd_script_list() {
    local raw
    raw=$(api_call GET /api/states 2>/dev/null) || {
        echo -e "${RED}Error: Failed to fetch states${NC}" >&2
        return 1
    }

    if command -v jq &> /dev/null; then
        echo -e "${GREEN}Scripts${NC}"
        echo ""
        printf "%-45s %-8s %-20s %s\n" "ENTITY_ID" "STATE" "LAST_TRIGGERED" "FRIENDLY_NAME"
        printf "%-45s %-8s %-20s %s\n" "─────────" "─────" "──────────────" "─────────────"
        echo "$raw" | jq -r '
            [.[] | select(.entity_id | startswith("script."))] |
            sort_by(.attributes.friendly_name // .entity_id) |
            .[] |
            [
                .entity_id,
                .state,
                (.attributes.last_triggered // "never" | if . == "never" then . else (.[0:19] | gsub("T"; " ")) end),
                (.attributes.friendly_name // "—")
            ] | @tsv
        ' | while IFS=$'\t' read -r eid state triggered name; do
            if [[ "$state" == "off" ]]; then
                printf "%-45s ${GREEN}%-8s${NC} %-20s %s\n" "$eid" "$state" "$triggered" "$name"
            else
                printf "%-45s ${BLUE}%-8s${NC} %-20s %s\n" "$eid" "$state" "$triggered" "$name"
            fi
        done
    else
        echo "$raw"
    fi
}

cmd_script_get() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha script get <entity_id>" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha script get script.movie_time" >&2
        echo "  ha script get movie_time" >&2
        return 1
    fi

    local script_id
    script_id=$(get_script_id "$1") || return 1

    api_call GET "/api/config/script/config/${script_id}"
}

cmd_script_trigger() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha script trigger <entity_id>" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_script_entity "$1")

    api_call POST /api/services/script/turn_on "{\"entity_id\": \"${entity_id}\"}" > /dev/null || return 1
    echo -e "${GREEN}Script '${entity_id}' triggered${NC}"
}

cmd_script_edit() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Entity ID and file required${NC}" >&2
        echo "Usage: ha script edit <entity_id> <file|->  (use - for stdin)" >&2
        echo "" >&2
        echo "Tip: Use 'ha script get <entity_id>' to see current config" >&2
        return 1
    fi

    local script_id
    script_id=$(get_script_id "$1") || return 1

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

    api_call POST "/api/config/script/config/${script_id}" "$config_json" > /dev/null || return 1
    echo -e "${GREEN}Script '${script_id}' updated successfully${NC}"
}

cmd_script_create() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Script ID and file required${NC}" >&2
        echo "Usage: ha script create <script_id> <file|->  (use - for stdin)" >&2
        echo "" >&2
        echo "The script_id becomes the entity ID: script.<script_id>" >&2
        echo "" >&2
        echo "JSON format:" >&2
        echo '  {' >&2
        echo '    "alias": "My Script",' >&2
        echo '    "sequence": [...],' >&2
        echo '    "mode": "single"' >&2
        echo '  }' >&2
        echo "" >&2
        echo "Example:" >&2
        echo "  echo '{\"alias\":\"Test\",\"sequence\":[],\"mode\":\"single\"}' | ha script create my_script -" >&2
        return 1
    fi

    local script_id="$1"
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

    api_call POST "/api/config/script/config/${script_id}" "$config_json" > /dev/null || return 1
    echo -e "${GREEN}Script created: script.${script_id}${NC}"
}

cmd_script_delete() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha script delete <entity_id> [-y]" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_script_entity "$1")

    local script_id
    script_id=$(get_script_id "$1") || return 1

    local skip_confirm="${2:-}"

    if [[ "$skip_confirm" != "-y" ]]; then
        echo -e "${YELLOW}Delete script '${entity_id}'? This cannot be undone.${NC}"
        read -rp "Type 'yes' to confirm: " answer
        if [[ "$answer" != "yes" ]]; then
            echo "Cancelled."
            return 0
        fi
    fi

    api_call DELETE "/api/config/script/config/${script_id}" > /dev/null || return 1
    echo -e "${GREEN}Script '${entity_id}' deleted${NC}"
}

cmd_script_trace() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha script trace <entity_id>" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_script_entity "$1")

    local script_id
    script_id=$(get_script_id "$1") || return 1

    local raw
    raw=$(ws_call "trace/list" "{\"domain\": \"script\"}") || return 1

    if command -v jq &> /dev/null; then
        # Filter traces for this specific script
        local filtered
        filtered=$(echo "$raw" | jq --arg id "$script_id" '[.[] | select(.item_id == $id)]')

        local count
        count=$(echo "$filtered" | jq 'length' 2>/dev/null)

        if [[ "$count" == "0" || -z "$count" ]]; then
            echo -e "${YELLOW}No traces found for '${entity_id}'${NC}"
            return 0
        fi

        echo -e "${GREEN}Traces for ${entity_id}${NC} (${count} runs)"
        echo ""
        printf "%-20s %-10s %-14s %-30s %s\n" "TIMESTAMP" "STATE" "EXECUTION" "TRIGGER" "RUN_ID"
        printf "%-20s %-10s %-14s %-30s %s\n" "─────────" "─────" "─────────" "───────" "──────"
        echo "$filtered" | jq -r '
            sort_by(.timestamp.start) | reverse |
            .[] |
            [
                (.timestamp.start // "" | .[0:19] | gsub("T"; " ")),
                (.state // "unknown"),
                (.script_execution // "—"),
                (.trigger // "—" | .[0:28]),
                (.run_id // "—")
            ] | @tsv
        ' | while IFS=$'\t' read -r ts state execution trigger run_id; do
            case "$state" in
                stopped) printf "%-20s ${GREEN}%-10s${NC} %-14s %-30s %s\n" "$ts" "$state" "$execution" "$trigger" "$run_id" ;;
                error)   printf "%-20s ${RED}%-10s${NC} %-14s %-30s %s\n" "$ts" "$state" "$execution" "$trigger" "$run_id" ;;
                *)       printf "%-20s ${BLUE}%-10s${NC} %-14s %-30s %s\n" "$ts" "$state" "$execution" "$trigger" "$run_id" ;;
            esac
        done
    else
        echo "$raw"
    fi
}

cmd_script_reload() {
    api_call POST /api/services/script/reload "{}" > /dev/null || return 1
    echo -e "${GREEN}Scripts reloaded${NC}"
}
