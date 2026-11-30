# shellcheck shell=bash
# Sourced by scripts/ha, never run on its own. Blueprints (WebSocket only).
# The colours (RED, GREEN, YELLOW, BLUE, NC), HA_URL and HA_TOKEN are set by the
# entry point before this file is sourced.
# shellcheck disable=SC2154

# Command: blueprint
cmd_blueprint() {
    if [[ $# -eq 0 ]]; then
        echo -e "${RED}Error: Subcommand required${NC}" >&2
        echo "Usage: ha blueprint <list|get|import|delete> [args...]" >&2
        echo "" >&2
        echo "Subcommands:" >&2
        echo "  list [domain]                     List blueprints (default: automation)" >&2
        echo "  get <path> [domain]               Get blueprint details" >&2
        echo "  import <url> [domain]             Import blueprint from URL" >&2
        echo "  delete <path> [domain] [-y]       Delete a blueprint" >&2
        echo "" >&2
        echo "Domains: automation (default), script" >&2
        return 1
    fi

    local subcmd="$1"
    shift

    case "$subcmd" in
        list)   cmd_blueprint_list "$@" ;;
        get)    cmd_blueprint_get "$@" ;;
        import) cmd_blueprint_import "$@" ;;
        delete) cmd_blueprint_delete "$@" ;;
        *)
            echo -e "${RED}Error: Unknown blueprint subcommand '${subcmd}'${NC}" >&2
            return 1
            ;;
    esac
}

cmd_blueprint_list() {
    local domain="${1:-automation}"

    local raw
    raw=$(ws_call "blueprint/list" "{\"domain\": \"${domain}\"}") || return 1

    if command -v jq &> /dev/null; then
        echo -e "${GREEN}Blueprints (${domain})${NC}"
        echo ""
        printf "%-40s %-35s %s\n" "PATH" "NAME" "DOMAIN"
        printf "%-40s %-35s %s\n" "────" "────" "──────"
        echo "$raw" | jq -r --arg domain "$domain" '
            to_entries |
            sort_by(.value.metadata.name // .key) |
            .[] |
            [
                .key,
                (.value.metadata.name // "—"),
                $domain
            ] | @tsv
        ' | while IFS=$'\t' read -r path name dom; do
            printf "%-40s %-35s %s\n" "$path" "$name" "$dom"
        done
    else
        echo "$raw"
    fi
}

cmd_blueprint_get() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Blueprint path required${NC}" >&2
        echo "Usage: ha blueprint get <path> [domain]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha blueprint get motion_light.yaml" >&2
        echo "  ha blueprint get motion_light.yaml automation" >&2
        return 1
    fi

    local path="$1"
    local domain="${2:-automation}"

    local raw
    raw=$(ws_call "blueprint/list" "{\"domain\": \"${domain}\"}") || return 1

    if command -v jq &> /dev/null; then
        local result
        result=$(echo "$raw" | jq --arg p "$path" '.[$p] // empty')
        if [[ -z "$result" ]]; then
            echo -e "${RED}Error: Blueprint '${path}' not found in domain '${domain}'${NC}" >&2
            return 1
        fi
        echo "$result" | jq .
    else
        echo "$raw"
    fi
}

cmd_blueprint_import() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: URL required${NC}" >&2
        echo "Usage: ha blueprint import <url> [domain]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha blueprint import https://community.home-assistant.io/..." >&2
        echo "  ha blueprint import https://github.com/... script" >&2
        return 1
    fi

    local url="$1"
    local domain="${2:-automation}"

    local data
    if command -v jq &> /dev/null; then
        data=$(jq -n --arg u "$url" '{url: $u}')
    else
        data="{\"url\": \"${url}\"}"
    fi

    local raw
    raw=$(ws_call "blueprint/import" "$data") || return 1

    if command -v jq &> /dev/null; then
        # Extract suggested filename and save
        local suggested_filename
        suggested_filename=$(echo "$raw" | jq -r '.suggested_filename // empty' 2>/dev/null)
        local blueprint_name
        blueprint_name=$(echo "$raw" | jq -r '.blueprint.metadata.name // empty' 2>/dev/null)

        if [[ -n "$suggested_filename" ]]; then
            # Save the imported blueprint
            local raw_yaml
            raw_yaml=$(echo "$raw" | jq -r '.raw_data // empty' 2>/dev/null)

            if [[ -n "$raw_yaml" ]]; then
                local save_data
                save_data=$(jq -n --arg d "$domain" --arg p "$suggested_filename" --arg y "$raw_yaml" \
                    '{domain: $d, path: $p, yaml: $y}')

                ws_call "blueprint/save" "$save_data" > /dev/null || {
                    echo -e "${YELLOW}Blueprint fetched but failed to save. Raw data:${NC}" >&2
                    echo "$raw" | jq .
                    return 1
                }
                echo -e "${GREEN}Blueprint imported: ${blueprint_name:-$suggested_filename} (${domain}/${suggested_filename})${NC}"
                return 0
            fi
        fi

        echo -e "${GREEN}Blueprint imported successfully${NC}"
        echo "$raw" | jq .
    else
        echo "$raw"
    fi
}

cmd_blueprint_delete() {
    if [[ $# -lt 1 ]]; then
        echo -e "${RED}Error: Blueprint path required${NC}" >&2
        echo "Usage: ha blueprint delete <path> [domain] [-y]" >&2
        echo "" >&2
        echo "Examples:" >&2
        echo "  ha blueprint delete motion_light.yaml" >&2
        echo "  ha blueprint delete motion_light.yaml automation -y" >&2
        return 1
    fi

    local path="$1"
    local domain="automation"
    local skip_confirm=""

    # Parse remaining args (domain and/or -y)
    shift
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -y) skip_confirm="-y" ;;
            *)  domain="$1" ;;
        esac
        shift
    done

    if [[ "$skip_confirm" != "-y" ]]; then
        echo -e "${YELLOW}Delete blueprint '${path}' from domain '${domain}'? This cannot be undone.${NC}"
        read -rp "Type 'yes' to confirm: " answer
        if [[ "$answer" != "yes" ]]; then
            echo "Cancelled."
            return 0
        fi
    fi

    local data
    if command -v jq &> /dev/null; then
        data=$(jq -n --arg d "$domain" --arg p "$path" '{domain: $d, path: $p}')
    else
        data="{\"domain\": \"${domain}\", \"path\": \"${path}\"}"
    fi

    ws_call "blueprint/delete" "$data" > /dev/null || return 1
    echo -e "${GREEN}Blueprint '${path}' deleted from domain '${domain}'${NC}"
}
