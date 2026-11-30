# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Entity id helpers: add the domain prefix, resolve the config id behind an entity.
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Helper: normalize automation entity_id (add prefix if missing)
normalize_automation_entity() {
    local input="$1"
    if [[ "$input" != automation.* ]]; then
        echo "automation.${input}"
    else
        echo "$input"
    fi
}

# Helper: get automation config ID from entity_id
get_automation_id() {
    local entity_id
    entity_id=$(normalize_automation_entity "$1")
    require_jq "to read the config ID of '${entity_id}'" || return 1

    local state_json
    state_json=$(api_call GET "/api/states/${entity_id}" 2>/dev/null) || {
        echo -e "${RED}Error: Automation '${entity_id}' not found${NC}" >&2
        return 1
    }

    local auto_id
    auto_id=$(jq -r '.attributes.id // empty' <<< "$state_json" 2>/dev/null)

    if [[ -z "$auto_id" ]]; then
        echo -e "${RED}Error: Could not get config ID for '${entity_id}'${NC}" >&2
        echo -e "${YELLOW}This automation may be YAML-based (not editable via API)${NC}" >&2
        return 1
    fi

    echo "$auto_id"
}

# Helper: normalize script entity_id (add prefix if missing)
normalize_script_entity() {
    local input="$1"
    if [[ "$input" != script.* ]]; then
        echo "script.${input}"
    else
        echo "$input"
    fi
}

# Helper: get script config ID from entity_id (object_id is the config ID)
get_script_id() {
    local entity_id
    entity_id=$(normalize_script_entity "$1")

    # Verify the entity exists
    api_call GET "/api/states/${entity_id}" &>/dev/null || {
        echo -e "${RED}Error: Script '${entity_id}' not found${NC}" >&2
        return 1
    }

    # Script config ID is simply the object_id (part after "script.")
    echo "${entity_id#script.}"
}

# Helper: normalize scene entity_id (add prefix if missing)
normalize_scene_entity() {
    local input="$1"
    if [[ "$input" != scene.* ]]; then
        echo "scene.${input}"
    else
        echo "$input"
    fi
}

# Helper: get scene config ID from entity_id
get_scene_id() {
    local entity_id
    entity_id=$(normalize_scene_entity "$1")
    require_jq "to read the config ID of '${entity_id}'" || return 1

    local state_json
    state_json=$(api_call GET "/api/states/${entity_id}" 2>/dev/null) || {
        echo -e "${RED}Error: Scene '${entity_id}' not found${NC}" >&2
        return 1
    }

    local scene_id
    scene_id=$(jq -r '.attributes.id // empty' <<< "$state_json" 2>/dev/null)

    if [[ -z "$scene_id" ]]; then
        echo -e "${RED}Error: Could not get config ID for '${entity_id}'${NC}" >&2
        echo -e "${YELLOW}This scene may be YAML-based (not editable via API)${NC}" >&2
        return 1
    fi

    echo "$scene_id"
}
