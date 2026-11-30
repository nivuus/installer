# shellcheck shell=bash
# The cases record.sh runs, one `t` per line:
#   t <name> <env: - or K=V;K=V> <stdin: - or literal text> <ha arguments...>
# test_ha_cli_commands.sh checks that every command and subcommand the
# dispatchers accept appears here at least once, as `t <name> <env> <stdin> <command> [<subcommand>]`.
# Entity names and data are fictional; fixtures/ holds the canned answers.

J='{"alias": "Updated", "trigger": [], "action": []}'
FAIL_REG='STUB_WS_FAIL=config/entity_registry/update'

# --- top level
t no-args         - - 
t help            - - help
t help-long       - - --help
t help-short      - - -h
t unknown         - - frobnicate

# --- entities, services, events, templates, raw
t states-all      - - states
t states-one      - - states light.living_room
t states-missing  - - states light.nowhere
t set-usage       - - set
t set             - - set sensor.test 42 '{"unit_of_measurement": "°C"}'
t set-no-attrs    - - set sensor.test 'texte accentué'
t call-usage      - - call light.living_room
t call            - - call light.living_room turn_on
t call-extra      - - call light.living_room turn_on '{"brightness": 255}'
t service-usage   - - service light
t service         - - service light turn_on '{"entity_id": "light.living_room"}'
t service-500     - - service light explode
t history-usage   - - history
t history         - - history light.living_room
t history-days    - - history light.living_room 7d
t history-minutes - - history light.living_room 30m
t history-bad     - - history light.living_room 2w
t log             - - log
t config          - - config
t events-usage    - - events
t events          - - events test_event '{"message": "Hello"}'
t template-usage  - - template
t template        - - template '{{ states("sensor.temperature") }} "q" \ ü'
t raw-usage       - - raw
t raw-get         - - raw /api/config
t raw-post        - - raw /api/services/light/turn_on POST '{"entity_id": "light.kitchen"}'
t raw-not-json    - - raw /api/not_json
t raw-unreachable - - raw /api/unreachable

# --- dashboards
t dashboard-usage    - - dashboard
t dashboard-unknown  - - dashboard frob
t dashboard-list     - - dashboard list
t dashboard-get      - - dashboard get
t dashboard-get-path - - dashboard get dashboard-server
t dashboard-set-usage - - dashboard set map
t dashboard-set      - '{"views": []}' dashboard set map -
t dashboard-set-file - - dashboard set map config.json
t dashboard-set-nofile - - dashboard set map nowhere.json
t dashboard-set-bad  - 'not json' dashboard set map -
t dashboard-set-fail STUB_WS_FAIL=lovelace/config/save '{"views": []}' dashboard set map -
t dashboard-delete-usage - - dashboard delete
t dashboard-delete-no - no dashboard delete map
t dashboard-delete-yes - yes dashboard delete map
t dashboard-delete-y - - dashboard delete map -y

# --- automations
t automation-usage    - - automation
t automation-unknown  - - automation frob
t automation-list     - - automation list
t automation-list-noreg STUB_WS_FAIL=config/entity_registry/list - automation list
t automation-list-down STUB_HTTP_STATUS='GET /api/states=000' - automation list
t automation-get-usage - - automation get
t automation-get      - - automation get kitchen_lights
t automation-get-full - - automation get automation.kitchen_lights
t automation-get-fallback - - automation get integration_managed
t automation-get-yaml - - automation get yaml_only
t automation-get-missing - - automation get nowhere
t automation-enable   - - automation enable kitchen_lights
t automation-enable-usage - - automation enable
t automation-disable  - - automation disable kitchen_lights
t automation-disable-usage - - automation disable
t automation-trigger  - - automation trigger kitchen_lights
t automation-trigger-usage - - automation trigger
t automation-edit-usage - - automation edit kitchen_lights
t automation-edit     - "$J" automation edit kitchen_lights -
t automation-edit-file - - automation edit kitchen_lights config.json
t automation-edit-nofile - - automation edit kitchen_lights nowhere.json
t automation-edit-bad - 'not json' automation edit kitchen_lights -
t automation-edit-500 STUB_HTTP_STATUS='POST /api/config/automation/config/1700000000001=500' "$J" automation edit kitchen_lights -
t automation-rename-usage - - automation rename kitchen_lights
t automation-rename   - - automation rename kitchen_lights 'Cuisine — lumières'
t automation-rename-nocfg - - automation rename integration_managed 'New'
t automation-category-usage - - automation category
t automation-category-get - - automation category kitchen_lights
t automation-category-get-none - - automation category yaml_only
t automation-category-get-unknown-id - - automation category integration_managed
t automation-category-get-fail STUB_WS_FAIL=config/entity_registry/list - automation category kitchen_lights
t automation-category-set - - automation category kitchen_lights lighting
t automation-category-create - - automation category kitchen_lights Climate
t automation-category-create-fail STUB_WS_FAIL=config/category_registry/create - automation category kitchen_lights Climate
t automation-category-set-fail "$FAIL_REG" - automation category kitchen_lights Security
t automation-icon-usage - - automation icon
t automation-icon-get - - automation icon kitchen_lights
t automation-icon-get-none - - automation icon yaml_only
t automation-icon-set - - automation icon kitchen_lights mdi:weather-sunny
t automation-icon-remove - - automation icon kitchen_lights ''
t automation-icon-set-fail "$FAIL_REG" - automation icon kitchen_lights mdi:x
t automation-create-usage - - automation create
t automation-create   - "$J" automation create -
t automation-create-file - - automation create config.json
t automation-create-bad - '{' automation create -
t automation-delete-usage - - automation delete
t automation-delete-no - no automation delete kitchen_lights
t automation-delete-yes - yes automation delete kitchen_lights
t automation-delete-y - - automation delete kitchen_lights -y
t automation-trace-usage - - automation trace
t automation-trace    - - automation trace kitchen_lights
t automation-trace-none - - automation trace integration_managed
t automation-trace-fail STUB_WS_FAIL=trace/list - automation trace kitchen_lights
t automation-reload   - - automation reload

# --- scripts
t script-usage        - - script
t script-unknown      - - script frob
t script-list         - - script list
t script-get-usage    - - script get
t script-get          - - script get movie_time
t script-get-missing  - - script get nowhere
t script-trigger      - - script trigger script.movie_time
t script-trigger-usage - - script trigger
t script-edit-usage   - - script edit movie_time
t script-edit         - "$J" script edit movie_time -
t script-edit-bad     - 'nope' script edit movie_time -
t script-create-usage - - script create my_script
t script-create       - "$J" script create my_script -
t script-create-file  - - script create my_script config.json
t script-delete-usage - - script delete
t script-delete-no    - no script delete movie_time
t script-delete-y     - - script delete movie_time -y
t script-trace-usage  - - script trace
t script-trace        - - script trace movie_time
t script-trace-none   - - script trace running_one
t script-reload       - - script reload

# --- scenes
t scene-usage         - - scene
t scene-unknown       - - scene frob
t scene-list          - - scene list
t scene-get-usage     - - scene get
t scene-get           - - scene get evening
t scene-get-yaml      - - scene get yaml_scene
t scene-activate-usage - - scene activate
t scene-activate      - - scene activate evening
t scene-activate-transition - - scene activate scene.evening --transition 5
t scene-activate-transition-missing - - scene activate evening --transition
t scene-activate-bad-option - - scene activate evening --fast
t scene-edit-usage    - - scene edit evening
t scene-edit          - "$J" scene edit evening -
t scene-create-usage  - - scene create
t scene-create        - "$J" scene create -
t scene-create-bad    - 'x' scene create -
t scene-delete-usage  - - scene delete
t scene-delete-no     - no scene delete evening
t scene-delete-yes    - yes scene delete evening
t scene-reload        - - scene reload

# --- blueprints
t blueprint-usage     - - blueprint
t blueprint-unknown   - - blueprint frob
t blueprint-list      - - blueprint list
t blueprint-list-script - - blueprint list script
t blueprint-get-usage - - blueprint get
t blueprint-get       - - blueprint get homeassistant/motion_light.yaml
t blueprint-get-missing - - blueprint get nowhere.yaml script
t blueprint-import-usage - - blueprint import
t blueprint-import    - - blueprint import https://example.test/presence.yaml
t blueprint-import-script - - blueprint import https://example.test/presence.yaml script
t blueprint-import-savefail STUB_WS_FAIL=blueprint/save - blueprint import https://example.test/presence.yaml
t blueprint-import-fail STUB_WS_FAIL=blueprint/import - blueprint import https://example.test/presence.yaml
t blueprint-delete-usage - - blueprint delete
t blueprint-delete-no - no blueprint delete community/notify.yaml
t blueprint-delete-y  - - blueprint delete community/notify.yaml script -y
t blueprint-delete-y-first - - blueprint delete community/notify.yaml -y script
