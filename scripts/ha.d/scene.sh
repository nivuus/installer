# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Scenes (REST).
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Command: scene
cmd_scene() {
    if [[ $# -eq 0 ]]; then
        echo -e "${RED}Error: Subcommand required${NC}" >&2
        echo "Usage: ha scene <list|get|activate|edit|create|delete|reload> [args...]" >&2
        echo "" >&2
        echo "Subcommands:" >&2
        echo "  list                          List all scenes" >&2
        echo "  get <entity_id>               Get scene configuration" >&2
        echo "  activate <entity_id>          Activate a scene" >&2
        echo "  edit <entity_id> <file|->     Update scene from file or stdin" >&2
        echo "  create <file|->               Create a new scene" >&2
        echo "  delete <entity_id> [-y]       Delete a scene" >&2
        echo "  reload                        Reload YAML scenes" >&2
        return 1
    fi

    local subcmd="$1"
    shift

    case "$subcmd" in
        list)     cmd_scene_list "$@" ;;
        get)      cmd_scene_get "$@" ;;
        activate) cmd_scene_activate "$@" ;;
        edit)     cmd_scene_edit "$@" ;;
        create)   cmd_scene_create "$@" ;;
        delete)   cmd_scene_delete "$@" ;;
        reload)   cmd_scene_reload "$@" ;;
        *)
            echo -e "${RED}Error: Unknown scene subcommand '${subcmd}'${NC}" >&2
            return 1
            ;;
    esac
}

cmd_scene_list() {
    local raw
    raw=$(api_call GET /api/states 2>/dev/null) || {
        echo -e "${RED}Error: Failed to fetch states${NC}" >&2
        return 1
    }

    if command -v jq &> /dev/null; then
        echo -e "${GREEN}Scenes${NC}"
        echo ""
        printf "%-40s %s\n" "ENTITY_ID" "FRIENDLY_NAME"
        printf "%-40s %s\n" "─────────" "─────────────"
        echo "$raw" | jq -r '
            [.[] | select(.entity_id | startswith("scene."))] |
            sort_by(.attributes.friendly_name // .entity_id) |
            .[] |
            [
                .entity_id,
                (.attributes.friendly_name // "—")
            ] | @tsv
        ' | while IFS=$'\t' read -r eid name; do
            printf "%-40s %s\n" "$eid" "$name"
        done
    else
        echo "$raw"
    fi
}

cmd_scene_get() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha scene get <entity_id>" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha scene get scene.movie_time" >&2
        echo "  ha scene get movie_time" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_scene_entity "$1")

    local scene_id
    scene_id=$(get_scene_id "$1") || return 1

    # Try config API first, fall back to entity state if it fails
    if ! api_call GET "/api/config/scene/config/${scene_id}" 2>/dev/null; then
        echo -e "${YELLOW}Config API unavailable for '${entity_id}', returning entity state${NC}" >&2
        api_call GET "/api/states/${entity_id}"
    fi
}

cmd_scene_activate() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha scene activate <entity_id> [--transition N]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha scene activate scene.movie_time" >&2
        echo "  ha scene activate movie_time --transition 5" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_scene_entity "$1")
    shift

    local data="{\"entity_id\": \"${entity_id}\"}"

    # Parse optional --transition flag
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --transition)
                if [[ $# -lt 2 ]]; then
                    echo -e "${RED}Error: --transition requires a value${NC}" >&2
                    return 1
                fi
                if command -v jq &> /dev/null; then
                    data=$(jq -n --arg eid "$entity_id" --argjson t "$2" '{entity_id: $eid, transition: $t}')
                else
                    data="{\"entity_id\": \"${entity_id}\", \"transition\": ${2}}"
                fi
                shift 2
                ;;
            *)
                echo -e "${RED}Error: Unknown option '${1}'${NC}" >&2
                return 1
                ;;
        esac
    done

    api_call POST /api/services/scene/turn_on "$data" > /dev/null || return 1
    echo -e "${GREEN}Scene '${entity_id}' activated${NC}"
}

cmd_scene_edit() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Entity ID and file required${NC}" >&2
        echo "Usage: ha scene edit <entity_id> <file|->  (use - for stdin)" >&2
        echo "" >&2
        echo "Tip: Use 'ha scene get <entity_id>' to see current config" >&2
        return 1
    fi

    local scene_id
    scene_id=$(get_scene_id "$1") || return 1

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

    api_call POST "/api/config/scene/config/${scene_id}" "$config_json" > /dev/null || return 1
    echo -e "${GREEN}Scene updated successfully${NC}"
}

cmd_scene_create() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: File required${NC}" >&2
        echo "Usage: ha scene create <file|->  (use - for stdin)" >&2
        echo "" >&2
        echo "JSON format:" >&2
        echo '  {' >&2
        echo '    "name": "My Scene",' >&2
        echo '    "entities": {' >&2
        echo '      "light.living_room": {"state": "on", "brightness": 200}' >&2
        echo '    }' >&2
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

    api_call POST "/api/config/scene/config/${new_id}" "$config_json" > /dev/null || return 1
    echo -e "${GREEN}Scene created (config ID: ${new_id})${NC}"
}

cmd_scene_delete() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha scene delete <entity_id> [-y]" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_scene_entity "$1")

    local scene_id
    scene_id=$(get_scene_id "$1") || return 1

    local skip_confirm="${2:-}"

    if [[ "$skip_confirm" != "-y" ]]; then
        echo -e "${YELLOW}Delete scene '${entity_id}'? This cannot be undone.${NC}"
        read -rp "Type 'yes' to confirm: " answer
        if [[ "$answer" != "yes" ]]; then
            echo "Cancelled."
            return 0
        fi
    fi

    api_call DELETE "/api/config/scene/config/${scene_id}" > /dev/null || return 1
    echo -e "${GREEN}Scene '${entity_id}' deleted${NC}"
}

cmd_scene_reload() {
    api_call POST /api/services/scene/reload "{}" > /dev/null || return 1
    echo -e "${GREEN}Scenes reloaded${NC}"
}
