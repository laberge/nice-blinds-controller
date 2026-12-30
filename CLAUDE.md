# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Home Assistant **custom integration** (HACS-distributed) that controls Nice blind/shade motors through a Nice HTTP/network controller (IT4WiFi, MyNice, etc.). The integration code lives in `custom_components/blinds_control/`. Everything in the repo root (`blinds`, `send_command.py`, `test_controller.py`, `*.zsh`) is **standalone CLI tooling** that talks to the same controller but is independent of Home Assistant.

There is no build step. The integration is tested with pytest; HACS structure validation runs in CI.

## Commands

- **Set up test env** (one time): `python3.14 -m venv .venv && .venv/bin/pip install -r requirements-test.txt`. This pulls `pytest-homeassistant` (Home Assistant's own test harness) and the Home Assistant release it pins. Python 3.14.2+ is required. To test a specific release, install both at that version: `.venv/bin/pip install -r requirements-test.txt homeassistant==2026.12.0 pytest-homeassistant==2026.12.0`. Never install `pytest-homeassistant-custom-component` (the retired harness) into the same environment.
- **Minimum-version env**: `hacs.json` promises HA 2026.9.0, which predates `pytest-homeassistant`. Test it in a separate venv: `python3.14 -m venv .venv-legacy && .venv-legacy/bin/pip install -r requirements-test-legacy.txt && .venv-legacy/bin/python -m pytest`. The tests run on both harnesses (`tests/conftest.py` imports `MockConfigEntry` from whichever is installed).
- **Run tests**: `.venv/bin/pytest` (config in `pyproject.toml`; `asyncio_mode=auto`). Single file: `.venv/bin/pytest tests/test_nice_protocol.py`; single test: `.venv/bin/pytest tests/test_cover.py::test_cover_position_and_states`.
- **Pre-commit** (runs tests + hygiene before every commit): `.venv/bin/pre-commit install` once; then it runs automatically. Manual: `.venv/bin/pre-commit run --all-files`. The `pytest` hook invokes `.venv/bin/pytest`, so the venv must exist.
- **Lint/validate**: CI (`.github/workflows/validate.yml`) runs HACS validation (`hacs/action@main`) and a pytest matrix: HA 2026.9.0 (legacy harness), 2026.11.3, 2026.12.0 and `stable` (read from Home Assistant's version feed each run). Each lane installs one exact version and `script/ci_env.py verify <version> <official|legacy>` fails the job if a different Home Assistant, or both harnesses, got installed. Each lane installs Home Assistant first and then the harness with `-c "$(python script/ci_env.py constraints)"`, the dependency pins that release shipped with; without it pip picks the newest transitive releases, which broke every pinned lane when habluetooth 10 came out (Dec 2026). Use the same two steps when a local env fails at fixture setup. Run the same check locally with `.venv/bin/python script/ci_env.py verify 2026.12.0 official`. Move the 2026.11.3 lane forward by hand.
- **CLI dev deps**: `pip install -r requirements.txt` (only needed for the standalone scripts; the HA integration relies on HA's bundled `aiohttp`).

## Tests

`tests/` mirrors the three integration layers. `conftest.py` holds the harness imports and sample controller XML. `test_init.py` covers entry setup/unload and service dispatch through `hass`. `test_arbitration.py` covers command ordering; its interleavings are driven by events through `tests/fakes.py` (`FakeController` can hold a request mid-flight, `SleepControl` holds the cover module's sleeps), never by real time. Tests run with `--disable-socket`; never point one at a real controller. The protocol layer is tested against mocked HTTP via `tests/http_mock.py` (`MockHTTP`, an aioresponses-style patch of `ClientSession._request`; aioresponses itself doesn't support aiohttp 3.14) (no HA needed); `cover` and `config_flow` use the `hass` fixture. When changing protocol endpoints, command codes, or the `adr`/`ept` ID convention, update `test_nice_protocol.py` in lockstep. `test_blinds_cli.py` covers the standalone `blinds` CLI (loaded from the extensionless script): parsing, command URLs, the connect-retry/diag log, argv handling, and a parity test that the CLI and `NiceController` derive identical device IDs.
- **Run the CLI**: `./blinds <open|close|stop|status|list|list-groups> ["<device name>"]` and `./blinds <open|close|stop>-group "<group>"`. Configure via env vars `BLINDS_URL`, `BLINDS_USER`, `BLINDS_PASS` (see `BLINDS_CLI_README.md`).
- **Diagnostics**: `./test_controller.py` probes the controller; `./send_command.py` sends raw commands by device ID.

## Releasing

Version is the single source of truth in `custom_components/blinds_control/manifest.json` (`version` field). Bump it, add a `CHANGELOG.md` entry, then commit. HACS picks up GitHub releases/tags and installs from the release's `blinds_control.zip` (`zip_release` in `hacs.json`), which `.github/workflows/release.yml` attaches when a release is published; a release without it can't be installed. `manifest.json` `requirements` must stay empty — pinning `aiohttp` there breaks HACS installs because HA already provides it (see CHANGELOG 1.9.2).

## Architecture

The integration has three layers, plus the command arbiter they share:

1. **`nice_protocol.py` — `NiceController`**: the only thing that speaks HTTP to the controller. Owns a single shared `aiohttp.ClientSession` (lazily created via `_ensure_initialized`, closed in `cleanup`). All controller knowledge lives here:
   - Basic auth is sent as UTF-8 (`aiohttp.encode_basic_auth`, same as the CLI's `_auth_headers`); pre-1.9.10 `BasicAuth` used Latin-1, so non-ASCII credentials changed bytes.
   - CGI endpoints: `cgi/devlst.xml` (device + status list), `cgi/grplst.xml` (groups), `cgi/grpitm.xml?num=` (one group's members), `cgi/devcmd.xml?adr=&ept=&cmd=` (single device command), `cgi/grpcmd.xml?req=R&num=&dat=` (group command).
   - Command codes: `stop=02`, `open=03`, `close=04` (group variant pads to `02000000`/`03000000`/`04000000`).
   - **Device ID format is `"adr,ept"` where `adr` is decimal and `ept` is uppercase hex** — the controller XML reports `adr`/`ept` as hex, so discovery converts `adr` hex→decimal but keeps `ept` as hex. Get this conversion wrong and commands silently hit the wrong device.
   - Position: `pos="255"` means unknown/None; otherwise 0–100. Status code `02`=opening, `03`=closing, `04`=open limit, `05`=closed limit.

2. **`cover.py` — entities** (polling lives in `coordinator.py`): `NiceStatusCoordinator` (a `DataUpdateCoordinator`) polls `get_all_device_status()` every 10s; all entities are `CoordinatorEntity` reading from `coordinator.data` (no per-entity polling). Two entity types:
   - `BlindsCover`: a single motor. Supports open/close/stop/set_position. Position control is **time-based dead reckoning** — it issues open/close, then a background task sleeps for `move_time * (delta/100)` and sends stop if its ticket is still current. There is no closed-loop seeking. 0 and 100 are plain close/open; an intermediate target with unknown current position raises `ServiceValidationError`. `move_time` is a config option (default 30s). Failed sends raise `HomeAssistantError`.
   - `BlindsGroupCover`: maps to a controller's **native hardware group** (`send_group_command`). Groups have no position feedback (`is_*` return False/None) and execute whatever actions are pre-programmed on the controller. A group command is one bus broadcast that a motor can miss, so `GROUP_VERIFY_DELAY` (6s) after each one a background task calls `NiceController.resend_to_unresponsive`: it reads membership from `cgi/grpitm.xml` (little-endian bitmask in `dat`, bit = endpoint + 32), judges each member against the pre-command snapshot (`check_members`: direction-aware; members without usable status are reported as unknown, not retried), and sends the command directly to members that did not react, skipping any a newer command has addressed. One member's failed re-send does not stop the rest. `send_group_command` raises `NiceCommandError` when the controller rejects the command or answers unreadably; no member check follows.

3. **`config_flow.py` — setup + options**: multi-step config flow (`http_connection` → `select_devices` → `review_groups`). Discovered devices/groups are stored **in the config entry's `data`** (not fetched at runtime), so adding devices/groups on the controller requires the Options flow's **Refresh Devices & Groups** action, which re-discovers and calls `async_reload`.

`__init__.py` owns startup and shutdown. `async_setup_entry` creates the `NiceController`, `NiceStatusCoordinator` and `CommandArbiter`, awaits the first refresh (raising `ConfigEntryNotReady` from the root so HA retries), reads each group's members into the arbiter, registers the controller device, and only then forwards the `cover` platform. Any failure or cancellation on the way closes all three. `hass.data[DOMAIN][entry_id]` holds `config`, `controller_device_id` (the controller's device-registry id, which `cover` passes as `via_device_id`; HA 2026.9+ rejects the old `via_device`), `controller`, `coordinator` and `arbiter`. Unload closes the arbiter (cancels and awaits pending tasks), shuts the coordinator down, then closes the HTTP session; a closed `NiceController` refuses further requests.

**`arbiter.py` — `CommandArbiter`**: one per controller, shared by every cover and group, so the newest command issued through the integration wins.
   - Every command takes a `CommandTicket` synchronously on arrival (`claim_device` / `claim_group`), before anything can suspend. A ticket supersedes older tickets for the motors it addresses; a group ticket addresses the group's cached members, or every motor when the members are unknown.
   - All sends go through `send_device` / `send_group`, which hold one lock for the duration of a single HTTP request, never across a travel sleep or the verify delay. An in-flight request cannot be recalled, so a newer command queues behind it and lands last.
   - Delayed follow-ups (the timed STOP of `set_position`, each direct re-send of the group member check) call `send_device` with the original ticket; it returns False without sending once a newer ticket covers that motor. The member check re-sends through a `GroupRecoveryGate`, which also refreshes the cached member list.
   - Follow-up tasks are registered with `track()`; `async_close()` cancels and awaits them and makes later sends return False.
   - Commands from outside the integration (remote, Nice app, web UI, the CLI) are invisible to it. Don't add logic that pretends otherwise.

## Conventions

- Groups are managed entirely in the Nice controller's web UI (`/grp_list.htm`); this codebase only reads and triggers them. Don't add group-membership editing here.
- The CLI scripts duplicate the protocol logic from `nice_protocol.py` deliberately (they must run without Home Assistant). When changing endpoints/command codes or the group member check, update both.
