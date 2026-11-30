# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Automations: list, get, enable, disable, trigger, edit, rename, create, delete, trace, reload.
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Command: automation
cmd_automation() {
    if [[ $# -eq 0 ]]; then
        echo -e "${RED}Error: Subcommand required${NC}" >&2
        echo "Usage: ha automation <list|get|enable|disable|trigger|edit|rename|category|icon|create|delete|trace|reload> [args...]" >&2
        echo "" >&2
        echo "Subcommands:" >&2
        echo "  list                              List all automations (with categories)" >&2
        echo "  get <entity_id>                   Get automation configuration" >&2
        echo "  enable <entity_id>                Enable an automation" >&2
        echo "  disable <entity_id>               Disable an automation" >&2
        echo "  trigger <entity_id>               Trigger an automation" >&2
        echo "  edit <entity_id> <file|->         Update automation from file or stdin" >&2
        echo "  rename <entity_id> <new_name>     Rename an automation" >&2
        echo "  category <entity_id> [name]       Get or set automation category" >&2
        echo "  icon <entity_id> [icon]           Get or set automation icon" >&2
        echo "  create <file|->                   Create a new automation" >&2
        echo "  delete <entity_id> [-y]           Delete an automation" >&2
        echo "  trace <entity_id>                 View recent execution traces" >&2
        echo "  reload                            Reload YAML automations" >&2
        return 1
    fi

    local subcmd="$1"
    shift

    case "$subcmd" in
        list)     cmd_automation_list "$@" ;;
        get)      cmd_automation_get "$@" ;;
        enable)   cmd_automation_enable "$@" ;;
        disable)  cmd_automation_disable "$@" ;;
        trigger)  cmd_automation_trigger "$@" ;;
        edit)     cmd_automation_edit "$@" ;;
        rename)   cmd_automation_rename "$@" ;;
        category) cmd_automation_category "$@" ;;
        icon)     cmd_automation_icon "$@" ;;
        create)   cmd_automation_create "$@" ;;
        delete)   cmd_automation_delete "$@" ;;
        trace)    cmd_automation_trace "$@" ;;
        reload)   cmd_automation_reload "$@" ;;
        *)
            echo -e "${RED}Error: Unknown automation subcommand '${subcmd}'${NC}" >&2
            return 1
            ;;
    esac
}

cmd_automation_list() {
    local raw
    raw=$(api_call GET /api/states 2>/dev/null) || {
        echo -e "${RED}Error: Failed to fetch states${NC}" >&2
        return 1
    }

    if command -v jq &> /dev/null; then
        # Build category lookup using temp files (entity registry can be >1MB)
        local cat_lookup_file
        cat_lookup_file=$(mktemp)
        echo '{}' > "$cat_lookup_file"

        # Fetch entity + category registries via WebSocket and build lookup
        local entity_reg_file cat_reg_file
        entity_reg_file=$(mktemp)
        cat_reg_file=$(mktemp)
        ws_call "config/entity_registry/list" > "$entity_reg_file" 2>/dev/null || true
        if [[ -s "$entity_reg_file" ]]; then
            ws_call "config/category_registry/list" '{"scope": "automation"}' > "$cat_reg_file" 2>/dev/null || true
            if [[ -s "$cat_reg_file" ]]; then
                jq -n --slurpfile entities "$entity_reg_file" --slurpfile cats "$cat_reg_file" '
                    ($cats[0] | map({(.category_id): .name}) | add // {}) as $cat_names |
                    [
                        $entities[0][] |
                        select(.entity_id | startswith("automation.")) |
                        select(.categories.automation != null) |
                        {(.entity_id): ($cat_names[.categories.automation] // "?")}
                    ] | add // {}
                ' > "$cat_lookup_file" 2>/dev/null || echo '{}' > "$cat_lookup_file"
            fi
        fi
        rm -f "$entity_reg_file" "$cat_reg_file"

        echo -e "${GREEN}Automations${NC}"
        echo ""
        printf "%-45s %-8s %-20s %-18s %s\n" "ENTITY_ID" "STATE" "LAST_TRIGGERED" "CATEGORY" "FRIENDLY_NAME"
        printf "%-45s %-8s %-20s %-18s %s\n" "─────────" "─────" "──────────────" "────────" "─────────────"

        echo "$raw" | jq -r --slurpfile cats "$cat_lookup_file" '
            ($cats[0] // {}) as $cat_map |
            [.[] | select(.entity_id | startswith("automation."))] |
            sort_by(.attributes.friendly_name // .entity_id) |
            .[] |
            [
                .entity_id,
                .state,
                (.attributes.last_triggered // "never" | if . == "never" then . else (.[0:19] | gsub("T"; " ")) end),
                ($cat_map[.entity_id] // "—"),
                (.attributes.friendly_name // "—")
            ] | @tsv
        ' | while IFS=$'\t' read -r eid state triggered category name; do
            if [[ "$state" == "on" ]]; then
                printf "%-45s ${GREEN}%-8s${NC} %-20s %-18s %s\n" "$eid" "$state" "$triggered" "$category" "$name"
            else
                printf "%-45s ${RED}%-8s${NC} %-20s %-18s %s\n" "$eid" "$state" "$triggered" "$category" "$name"
            fi
        done
        rm -f "$cat_lookup_file"
    else
        echo "$raw"
    fi
}

cmd_automation_get() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation get <entity_id>" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha automation get automation.morning_routine" >&2
        echo "  ha automation get morning_routine" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")

    local auto_id
    auto_id=$(get_automation_id "$1") || return 1

    # Try config API first, fall back to entity state if it fails (e.g. integration-managed automations)
    if ! api_call GET "/api/config/automation/config/${auto_id}" 2>/dev/null; then
        echo -e "${YELLOW}Config API unavailable for '${entity_id}', returning entity state${NC}" >&2
        api_call GET "/api/states/${entity_id}"
    fi
}

cmd_automation_enable() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation enable <entity_id>" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")

    api_call POST /api/services/automation/turn_on "{\"entity_id\": \"${entity_id}\"}" > /dev/null || return 1
    echo -e "${GREEN}Automation '${entity_id}' enabled${NC}"
}

cmd_automation_disable() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation disable <entity_id>" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")

    api_call POST /api/services/automation/turn_off "{\"entity_id\": \"${entity_id}\"}" > /dev/null || return 1
    echo -e "${GREEN}Automation '${entity_id}' disabled${NC}"
}

cmd_automation_trigger() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation trigger <entity_id>" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")

    api_call POST /api/services/automation/trigger "{\"entity_id\": \"${entity_id}\"}" > /dev/null || return 1
    echo -e "${GREEN}Automation '${entity_id}' triggered${NC}"
}

cmd_automation_edit() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Entity ID and file required${NC}" >&2
        echo "Usage: ha automation edit <entity_id> <file|->  (use - for stdin)" >&2
        echo "" >&2
        echo "Tip: Use 'ha automation get <entity_id>' to see current config" >&2
        return 1
    fi

    local auto_id
    auto_id=$(get_automation_id "$1") || return 1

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

    api_call POST "/api/config/automation/config/${auto_id}" "$config_json" > /dev/null || return 1
    echo -e "${GREEN}Automation updated successfully${NC}"
}

cmd_automation_rename() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Entity ID and new name required${NC}" >&2
        echo "Usage: ha automation rename <entity_id> <new_name>" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha automation rename morning_routine \"Morning Wake Up\"" >&2
        return 1
    fi

    # get_automation_id refuses to run without jq, which the alias edit below needs too.
    local auto_id
    auto_id=$(get_automation_id "$1") || return 1

    local new_name="$2"

    # Get current config
    local config_json
    config_json=$(api_call GET "/api/config/automation/config/${auto_id}" 2>/dev/null) || {
        echo -e "${RED}Error: Failed to get automation config${NC}" >&2
        return 1
    }

    # Replace alias with new name
    local updated_json
    updated_json=$(echo "$config_json" | jq --arg name "$new_name" '.alias = $name') || {
        echo -e "${RED}Error: Failed to update alias${NC}" >&2
        return 1
    }

    api_call POST "/api/config/automation/config/${auto_id}" "$updated_json" > /dev/null || return 1
    echo -e "${GREEN}Automation renamed to '${new_name}'${NC}"
}

cmd_automation_create() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: File required${NC}" >&2
        echo "Usage: ha automation create <file|->  (use - for stdin)" >&2
        echo "" >&2
        echo "JSON format:" >&2
        echo '  {' >&2
        echo '    "alias": "My Automation",' >&2
        echo '    "description": "...",' >&2
        echo '    "trigger": [...],' >&2
        echo '    "condition": [...],' >&2
        echo '    "action": [...]' >&2
        echo '  }' >&2
        return 1
    fi

    local file="$1"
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

    # Generate a unique config ID (13-digit timestamp like HA UI)
    local new_id
    new_id=$(date +%s%3N)

    api_call POST "/api/config/automation/config/${new_id}" "$config_json" > /dev/null || return 1
    echo -e "${GREEN}Automation created (config ID: ${new_id})${NC}"
}

cmd_automation_delete() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation delete <entity_id> [-y]" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")

    local auto_id
    auto_id=$(get_automation_id "$1") || return 1

    local skip_confirm="${2:-}"

    if [[ "$skip_confirm" != "-y" ]]; then
        echo -e "${YELLOW}Delete automation '${entity_id}'? This cannot be undone.${NC}"
        read -rp "Type 'yes' to confirm: " answer
        if [[ "$answer" != "yes" ]]; then
            echo "Cancelled."
            return 0
        fi
    fi

    api_call DELETE "/api/config/automation/config/${auto_id}" > /dev/null || return 1
    echo -e "${GREEN}Automation '${entity_id}' deleted${NC}"
}

cmd_automation_trace() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation trace <entity_id>" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")

    local auto_id
    auto_id=$(get_automation_id "$1") || return 1

    local raw
    raw=$(ws_call "trace/list" "{\"domain\": \"automation\"}") || return 1

    if command -v jq &> /dev/null; then
        # Filter traces for this specific automation
        local filtered
        filtered=$(echo "$raw" | jq --arg id "$auto_id" '[.[] | select(.item_id == $id)]')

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

cmd_automation_reload() {
    api_call POST /api/services/automation/reload "{}" > /dev/null || return 1
    echo -e "${GREEN}Automations reloaded${NC}"
}
