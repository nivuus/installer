# Home Assistant CLI (/usr/local/bin/ha)

### Home Assistant CLI (`/usr/local/bin/ha`)

Bash CLI for the Home Assistant REST + WebSocket API. Covers entity state management, service calls, and full CRUD on automations, scripts, and dashboards. Uses `curl` for REST, embedded Python + `aiohttp` for WebSocket (traces, dashboards). Output is colorized with `jq` formatting.

**CRITICAL**: NEVER edit `.storage/` files directly. Always use the `ha` CLI to modify Home Assistant configuration (dashboards, automations, etc.). Direct file edits can corrupt HA state or be overwritten.

**Config**: `HA_TOKEN` comes from the environment or from `~/.config/nivuus/ha.conf` (`HA_URL` + `HA_TOKEN`, sourced last, so it wins over the environment). The file must belong to the caller with mode 600, or the CLI refuses to run. `HA_URL` defaults to `http://localhost:8123`; the token has **no default** - without one the CLI exits before any request. Never put a token back into `scripts/ha`: it is installed world-readable in `/usr/local/bin`. The token reaches curl as a header file (`-H @<(printf ...)`), never in its argv, which any local user can read in `/proc/<pid>/cmdline`. Test: `scripts/tests/test_ha_cli_token.sh`.

**Layout (2026-11-30)**: `scripts/ha` is a thin entry point (config, token gate, dispatcher) that
sources its commands from `scripts/ha.d/*.sh` - `api` (curl + WebSocket transport), `ids` (entity
id helpers), `core` (states/set/call/service/history/log/config/events/template/raw), `dashboard`,
`automation`, `automation_registry` (category + icon), `script`, `scene`, `blueprint`, `help`.
The modules are found next to the **real** file of the entry point (`readlink -f`), so the
installed tree is `/usr/local/lib/nivuus-ha/{ha,ha.d/}` with `/usr/local/bin/ha` a symlink to it;
a missing module is refused by name. Until that date the full CLI (2017 lines) existed only on
the host as `/usr/local/bin/ha`; the repo held a 288-line ancestor.

Deploy or update (as root, from a checkout of `origin/main`):

```bash
install -d -m 755 /usr/local/lib/nivuus-ha/ha.d
install -m 644 scripts/ha.d/*.sh /usr/local/lib/nivuus-ha/ha.d/
install -m 755 scripts/ha /usr/local/lib/nivuus-ha/ha
ln -sfn /usr/local/lib/nivuus-ha/ha /usr/local/bin/ha
```

Modules first, entry point last: the old entry point never reads `ha.d/`, the new one needs it.
Not `/usr/local/lib/nivuus/`: that directory is 750, which would lock out any non-root caller.

**Characterisation test**: `scripts/tests/test_ha_cli_commands.sh` runs 159 cases (every command
and subcommand, usage errors, HTTP 4xx/5xx/unreachable, WebSocket failures, confirmations) against
a stub `curl`, a stub `python3` (logs the WebSocket type/data and a digest of the embedded Python
program) and a frozen `date`, once with `jq` and once without, and diffs the result against
`scripts/tests/ha_cli/expected/`. Those transcripts were recorded from the single-file host copy
before the split, then re-recorded once for an intended change: the token reaches curl as a header
file (`-H @<(printf ...)`), never on its argv (`/proc/<pid>/cmdline` is world-readable), as in PR #68;
`test_ha_cli_token.sh` asserts it. Regenerate them (`ha_cli/record.sh <ha> jq|nojq`) only when a behaviour change
is intended. The suite also fails if a dispatcher arm has no case. Needs `jq`.

**jq**: optional for most commands, which only pretty-print with it and print the raw JSON
without it. The commands that must *read* a value out of an answer cannot do without it:
the config ID lookup (`automation get/edit/rename/delete/trace`, `scene get/edit/delete`) and
`automation category`/`icon`. They call `require_jq` (in `scripts/ha`) first and stop with
"jq is required ..., and it is not installed" before any request. Until 2026-11-30 they piped
`echo "$json" | jq` into a missing jq: the lookup then claimed "may be YAML-based", category/icon
claimed "no category/icon set", and the nojq transcript failed intermittently on an extra
`echo: write error: Broken pipe` (the shell gives up on jq before or after echo writes). The
suite now fails on any `jq: command not found` in the nojq transcript. python3 is not used
instead: the CLI needs it only for WebSocket calls (it is installed on the host only as the
package engine's activation requirement, and the CLI itself is deployed by hand), `category`,
`icon` and `rename` must also *build* JSON around user text, and the suite stubs `python3` as
the WebSocket client. The same suite's coverage check once read `printf | grep -q` under
`pipefail`, which failed at random ("command history has no case") when grep exited first.

```bash
# Entity & state management
ha states                              # List all entity states (JSON)
ha states <entity_id>                  # Get specific entity state
ha set <entity_id> <state> [attr_json] # Set entity state + optional attributes
ha call <entity_id> <action> [data]    # Shortcut: call service on entity (auto-detects domain)
ha service <domain> <service> [data]   # Call any HA service
ha history <entity_id> [duration]      # State history (duration: Nh/Nd/Nm, default 24h)
ha log                                 # View HA error log
ha config                              # Get HA configuration
ha events <type> [data]                # Fire a custom event
ha template '<jinja2>'                 # Render a Jinja2 template
ha raw <endpoint> [method] [data]      # Raw REST API call (any endpoint)

# Automations (REST + WebSocket for traces/categories)
ha automation list                     # Table: entity_id, state (on/off), last_triggered, category, name
ha automation get <entity_id>          # Get config JSON (uses config ID from attributes)
ha automation enable <entity_id>       # Turn on
ha automation disable <entity_id>      # Turn off
ha automation trigger <entity_id>      # Trigger immediately
ha automation edit <entity_id> <file|->  # Update config from file or stdin
ha automation rename <entity_id> <name>  # Rename automation (updates alias in config)
ha automation category <entity_id>     # Get current category
ha automation category <entity_id> <name>  # Set category (auto-creates if needed, uses WebSocket entity/category registry)
ha automation icon <entity_id>         # Get current icon
ha automation icon <entity_id> <icon>  # Set icon (mdi:...), use "" to remove
ha automation create <file|->          # Create new (auto-generates timestamp config ID)
ha automation delete <entity_id> [-y]  # Delete (-y skips confirmation)
ha automation trace <entity_id>        # Execution traces via WebSocket (timestamp, state, trigger)
ha automation reload                   # Reload YAML automations

# Scripts (REST + WebSocket for traces)
ha script list                         # Table: entity_id, state (off/running), last_triggered, name
ha script get <entity_id>              # Get config JSON (slug = object_id, no attributes lookup)
ha script trigger <entity_id>          # Run script (script.turn_on)
ha script edit <entity_id> <file|->    # Update config from file or stdin
ha script create <script_id> <file|->  # Create new (user provides slug, becomes script.<slug>)
ha script delete <entity_id> [-y]      # Delete (-y skips confirmation)
ha script trace <entity_id>            # Execution traces via WebSocket
ha script reload                       # Reload YAML scripts

# Scenes (REST - same pattern as automations)
ha scene list                          # Table: entity_id, friendly_name
ha scene get <entity_id>               # Get config via attributes.id lookup
ha scene activate <entity_id>          # Activate scene (with optional --transition N)
ha scene edit <entity_id> <file|->     # Update config from file or stdin
ha scene create <file|->               # Create new (auto-generates timestamp config ID)
ha scene delete <entity_id> [-y]       # Delete (-y skips confirmation)
ha scene reload                        # Reload YAML scenes

# Blueprints (WebSocket only)
ha blueprint list [domain]             # Table: path, name, domain (default: automation)
ha blueprint get <path> [domain]       # Get blueprint details from list result
ha blueprint import <url> [domain]     # Import from URL + auto-save
ha blueprint delete <path> [domain] [-y]  # Delete (-y skips confirmation)

# Dashboards (WebSocket only - Lovelace)
ha dashboard list                      # Table: url_path, title, mode, sidebar, admin
ha dashboard get [url_path]            # Get config JSON (default dashboard if omitted)
ha dashboard set <url_path> <file|->   # Update from file or stdin
ha dashboard delete <url_path> [-y]    # Delete (-y skips confirmation)
```

**Key implementation details**:
- Entity ID prefix is auto-added: `ha script get my_script` → looks up `script.my_script`
- Automations and scenes use a config ID stored in `attributes.id` (API lookup required); scripts use the object_id directly
- `automation create` and `scene create` auto-generate a timestamp ID; `script create` requires an explicit slug
- File arguments accept `-` for stdin: `echo '{"alias":"test"}' | ha script create my_id -`
- All delete commands prompt for confirmation unless `-y` is passed
- Blueprints default to `automation` domain; pass `script` as second arg for script blueprints
- `blueprint import` fetches + auto-saves via `blueprint/save` WebSocket call
