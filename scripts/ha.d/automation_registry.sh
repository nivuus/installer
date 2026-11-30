# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Automation category and icon, kept in the entity and category registries (WebSocket).
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

cmd_automation_category() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation category <entity_id> [category_name]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha automation category morning_routine              # Get current category" >&2
        echo "  ha automation category morning_routine \"Lighting\"   # Set category" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")
    require_jq "to read and write the entity and category registries" || return 1

    if [[ $# -ge 2 ]]; then
        # Set category
        local category_name="$2"

        # Get existing categories to find or create
        local categories_raw
        categories_raw=$(ws_call "config/category_registry/list" '{"scope": "automation"}' 2>/dev/null) || {
            echo -e "${RED}Error: Failed to fetch category registry${NC}" >&2
            return 1
        }

        # Find category by name (case-insensitive)
        local cat_id
        cat_id=$(echo "$categories_raw" | jq -r --arg name "$category_name" '
            [.[] | select(.name | ascii_downcase == ($name | ascii_downcase))] |
            first // empty | .category_id // empty
        ' 2>/dev/null)

        # Create category if not found
        if [[ -z "$cat_id" ]]; then
            echo -e "${YELLOW}Category '${category_name}' not found, creating...${NC}"
            local create_result
            create_result=$(ws_call "config/category_registry/create" "$(jq -n --arg name "$category_name" --arg scope "automation" '{scope: $scope, name: $name}')" 2>/dev/null) || {
                echo -e "${RED}Error: Failed to create category${NC}" >&2
                return 1
            }
            cat_id=$(echo "$create_result" | jq -r '.category_id // empty' 2>/dev/null)
            if [[ -z "$cat_id" ]]; then
                echo -e "${RED}Error: Failed to get ID of created category${NC}" >&2
                return 1
            fi
            echo -e "${GREEN}Category '${category_name}' created${NC}"
        fi

        # Update entity registry with the category
        ws_call "config/entity_registry/update" "$(jq -n --arg eid "$entity_id" --arg cid "$cat_id" '{entity_id: $eid, categories: {automation: $cid}}')" > /dev/null || {
            echo -e "${RED}Error: Failed to update entity category${NC}" >&2
            return 1
        }

        echo -e "${GREEN}Category for '${entity_id}' set to '${category_name}'${NC}"
    else
        # Get category
        local entities_raw
        entities_raw=$(ws_call "config/entity_registry/list" 2>/dev/null) || {
            echo -e "${RED}Error: Failed to fetch entity registry${NC}" >&2
            return 1
        }

        local cat_id
        cat_id=$(echo "$entities_raw" | jq -r --arg eid "$entity_id" '
            [.[] | select(.entity_id == $eid)] | first // empty |
            .categories.automation // empty
        ' 2>/dev/null)

        if [[ -z "$cat_id" ]]; then
            echo -e "${YELLOW}No category set for '${entity_id}'${NC}"
            return 0
        fi

        # Resolve category ID to name
        local categories_raw
        categories_raw=$(ws_call "config/category_registry/list" '{"scope": "automation"}' 2>/dev/null) || {
            echo -e "${RED}Error: Failed to fetch category registry${NC}" >&2
            return 1
        }

        local cat_name
        cat_name=$(echo "$categories_raw" | jq -r --arg cid "$cat_id" '
            [.[] | select(.category_id == $cid)] | first // empty | .name // empty
        ' 2>/dev/null)

        if [[ -n "$cat_name" ]]; then
            echo -e "${GREEN}Category:${NC} ${cat_name}"
        else
            echo -e "${YELLOW}Category ID '${cat_id}' (name not found)${NC}"
        fi
    fi
}

cmd_automation_icon() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha automation icon <entity_id> [icon]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha automation icon morning_routine                # Get current icon" >&2
        echo "  ha automation icon morning_routine mdi:weather-sunny  # Set icon" >&2
        echo "  ha automation icon morning_routine \"\"              # Remove custom icon" >&2
        return 1
    fi

    local entity_id
    entity_id=$(normalize_automation_entity "$1")
    require_jq "to read and write the entity registry" || return 1

    if [[ $# -ge 2 ]]; then
        # Set icon (empty string removes custom icon)
        local icon="$2"
        local icon_value
        if [[ -z "$icon" ]]; then
            icon_value="null"
        else
            icon_value="$(jq -n --arg i "$icon" '$i')"
        fi

        ws_call "config/entity_registry/update" "$(jq -n --arg eid "$entity_id" --argjson icon "$icon_value" '{entity_id: $eid, icon: $icon}')" > /dev/null || {
            echo -e "${RED}Error: Failed to update icon${NC}" >&2
            return 1
        }

        if [[ -z "$icon" ]]; then
            echo -e "${GREEN}Custom icon removed for '${entity_id}'${NC}"
        else
            echo -e "${GREEN}Icon for '${entity_id}' set to '${icon}'${NC}"
        fi
    else
        # Get icon
        local entities_raw
        entities_raw=$(ws_call "config/entity_registry/list" 2>/dev/null) || {
            echo -e "${RED}Error: Failed to fetch entity registry${NC}" >&2
            return 1
        }

        local icon
        icon=$(echo "$entities_raw" | jq -r --arg eid "$entity_id" '
            [.[] | select(.entity_id == $eid)] | first // empty | .icon // empty
        ' 2>/dev/null)

        if [[ -n "$icon" ]]; then
            echo -e "${GREEN}Icon:${NC} ${icon}"
        else
            echo -e "${YELLOW}No custom icon set for '${entity_id}'${NC}"
        fi
    fi
}
