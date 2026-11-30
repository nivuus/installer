# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Entity, state, service, event, template and raw REST commands.
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Command: states
cmd_states() {
    if [[ $# -eq 0 ]]; then
        # List all states
        api_call GET /api/states
    else
        # Get specific entity state
        local entity_id="$1"
        api_call GET "/api/states/${entity_id}"
    fi
}

# Command: service
cmd_service() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Invalid service command${NC}" >&2
        echo "Usage: ha service <domain> <service> [data]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha service light turn_on '{\"entity_id\": \"light.living_room\"}'" >&2
        echo "  ha service switch toggle '{\"entity_id\": \"switch.bedroom\"}'" >&2
        echo "  ha service automation trigger '{\"entity_id\": \"automation.morning_routine\"}'" >&2
        return 1
    fi

    local domain="$1"
    local service="$2"
    local data="${3:-"{}"}"

    api_call POST "/api/services/${domain}/${service}" "$data"
}

# Command: config
cmd_config() {
    api_call GET /api/config
}

# Command: events
cmd_events() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Event type required${NC}" >&2
        echo "Usage: ha events <event_type> [data]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha events test_event" >&2
        echo "  ha events custom_event '{\"message\": \"Hello\"}'" >&2
        return 1
    fi

    local event_type="$1"
    local data="${2:-"{}"}"

    api_call POST "/api/events/${event_type}" "$data"
}

# Command: raw
cmd_raw() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Endpoint required${NC}" >&2
        echo "Usage: ha raw <endpoint> [method] [data]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha raw /api/config" >&2
        echo "  ha raw /api/states/light.living_room GET" >&2
        echo "  ha raw /api/services/light/turn_on POST '{\"entity_id\": \"light.kitchen\"}'" >&2
        return 1
    fi

    local endpoint="$1"
    local method="${2:-GET}"
    local data="${3:-}"

    api_call "$method" "$endpoint" "$data"
}

# Command: template
cmd_template() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Template required${NC}" >&2
        echo "Usage: ha template <template_string>" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha template '{{ states(\"sensor.temperature\") }}'" >&2
        echo "  ha template '{{ state_attr(\"light.living_room\", \"brightness\") }}'" >&2
        return 1
    fi

    local template="$1"
    local data

    # Use jq to properly escape the JSON if available, otherwise manual escape
    if command -v jq &> /dev/null; then
        data=$(jq -n --arg tpl "$template" '{template: $tpl}')
    else
        # Manual escape: escape backslashes first, then quotes
        local escaped_template="${template//\\/\\\\}"
        escaped_template="${escaped_template//\"/\\\"}"
        data="{\"template\": \"${escaped_template}\"}"
    fi

    api_call POST /api/template "$data"
}

# Command: set
cmd_set() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Entity ID and state required${NC}" >&2
        echo "Usage: ha set <entity_id> <state> [attributes_json]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha set sensor.temperature 22.5" >&2
        echo "  ha set sensor.temperature 22.5 '{\"unit_of_measurement\": \"°C\"}'" >&2
        echo "  ha set switch.my_switch on" >&2
        return 1
    fi

    local entity_id="$1"
    local state="$2"
    local attributes="${3:-"{}"}"

    local data
    if command -v jq &> /dev/null; then
        data=$(jq -n --arg s "$state" --argjson a "$attributes" '{state: $s, attributes: $a}')
    else
        data="{\"state\": \"${state}\", \"attributes\": ${attributes}}"
    fi

    api_call POST "/api/states/${entity_id}" "$data"
}

# Command: call
cmd_call() {
    if [[ $# -lt 2 ]]; then
        echo -e "${RED}Error: Entity ID and action required${NC}" >&2
        echo "Usage: ha call <entity_id> <action> [extra_data_json]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha call light.living_room turn_on" >&2
        echo "  ha call light.living_room turn_on '{\"brightness\": 255}'" >&2
        echo "  ha call switch.fan toggle" >&2
        echo "  ha call automation.morning trigger" >&2
        return 1
    fi

    local entity_id="$1"
    local action="$2"
    local extra="${3:-}"
    local domain="${entity_id%%.*}"

    local data
    if [[ -n "$extra" ]] && command -v jq &> /dev/null; then
        data=$(echo "$extra" | jq --arg eid "$entity_id" '. + {entity_id: $eid}')
    elif [[ -n "$extra" ]]; then
        data="${extra/%\}/,\"entity_id\":\"${entity_id}\"\}}"
    else
        data="{\"entity_id\": \"${entity_id}\"}"
    fi

    api_call POST "/api/services/${domain}/${action}" "$data"
}

# Command: history
cmd_history() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Entity ID required${NC}" >&2
        echo "Usage: ha history <entity_id> [duration]" >&2
        echo "" >&2
        echo "Duration format: Nh (hours), Nd (days), Nm (minutes)" >&2
        echo "Default: 24h" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha history sensor.temperature" >&2
        echo "  ha history sensor.temperature 2h" >&2
        echo "  ha history sensor.temperature 7d" >&2
        return 1
    fi

    local entity_id="$1"
    local duration="${2:-24h}"

    # Parse duration to seconds
    local seconds=0
    if [[ "$duration" =~ ^([0-9]+)h$ ]]; then
        seconds=$(( ${BASH_REMATCH[1]} * 3600 ))
    elif [[ "$duration" =~ ^([0-9]+)d$ ]]; then
        seconds=$(( ${BASH_REMATCH[1]} * 86400 ))
    elif [[ "$duration" =~ ^([0-9]+)m$ ]]; then
        seconds=$(( ${BASH_REMATCH[1]} * 60 ))
    else
        echo -e "${RED}Error: Invalid duration '${duration}'. Use Nh, Nd, or Nm (e.g., 2h, 7d, 30m)${NC}" >&2
        return 1
    fi

    local start_time
    start_time=$(date -u -d "@$(($(date +%s) - seconds))" +%Y-%m-%dT%H:%M:%S 2>/dev/null || \
                 date -u -v-${seconds}S +%Y-%m-%dT%H:%M:%S 2>/dev/null)

    api_call GET "/api/history/period/${start_time}?filter_entity_id=${entity_id}&minimal_response"
}

# Command: log
cmd_log() {
    api_call GET /api/error_log
}
