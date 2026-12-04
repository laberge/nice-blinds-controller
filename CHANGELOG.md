# Changelog

All notable changes to the Nice Blinds Controller integration will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.9.14] - 2026-12-03

### Fixed
- **A newer command now always wins over older follow-up work.** Two things the integration does on a delay could act after you had already sent something else: the direct re-send to a group member that missed a broadcast, and the STOP that ends a timed position move. A group OPEN followed quickly by STOP could still re-send OPEN to a blind; setting 50% and then pressing Close could stop the blind part-way down. Every command issued through the integration now takes a place in one order per controller, shared by all blinds and groups. A delayed re-send or STOP goes out only if nothing newer has addressed that blind, whether the newer command was for the blind itself or for any group it belongs to. Commands are sent to the controller one at a time in the order they arrive, so a STOP pressed while an earlier command is still being sent lands after it.
- **The member check after a group command looks at direction.** A blind still travelling the wrong way now counts as having missed the command, even though its position changed. A blind already moving the right way is left alone, even when it reports no position. A member with no usable status is reported as unknown instead of being silently skipped. If the direct re-send to one member fails, the others still get theirs.
- **A group command the controller rejects now fails the action** instead of logging a warning and then re-sending the command to every member. The same applies when the controller's answer cannot be read.
- **Failed commands fail the action.** Open, close, stop and set position used to log the error and report success. They now raise, so the UI and automations see the failure.
- **Set position no longer treats an unknown position as closed.** Asking for an in-between position on a blind that reports no position now fails with a message telling you to open or close it fully first. 0% and 100% are sent as plain close and open (the motor stops at its own limit) and work with the position unknown. Asking for the position the blind is already at sends nothing.
- **Startup with the controller offline no longer leaks an HTTP session** or logs a Home Assistant error about `ConfigEntryNotReady`. The first connection is now made by the integration itself before the cover platform loads, so Home Assistant retries cleanly until the controller answers. Sessions are also closed when setup is cancelled or the platform fails to load.
- **Unload and reload stop all pending work.** Pending member checks and timed STOPs are cancelled and awaited before the HTTP session closes, and nothing can open a new session afterwards.
- **Refresh Devices & Groups reports a failed reload.** It used to say it had succeeded. The newly discovered devices and groups are still saved in that case; the message says so.
- The options flow no longer clears the entry's stored options when it finishes.

### Changed
- Setup reads each group's member list from the controller (`cgi/grpitm.xml`, one request per group), so the ordering above knows which blinds a group command addresses. If a list cannot be read, that group's commands cancel pending follow-up work for every blind until the next member check reads it.
- `blinds` CLI group commands use the same direction-aware member check, report each member whose direct re-send failed (and exit non-zero), and name members whose status could not be read.
- Tests moved to `pytest-homeassistant`, Home Assistant's own test harness, which replaces `pytest-homeassistant-custom-component`. CI installs Home Assistant and the harness at one exact version and fails if anything else got installed. It runs 2026.11.3, 2026.12.0 and the current stable release, plus the 2026.9.0 minimum on the old harness in a separate environment.

### Known limits
- Only commands sent through this integration are ordered. A wall remote, the Nice app, the controller's web UI and the `blinds` CLI talk to the motors without the integration knowing, so a pending re-send or timed STOP can still follow one of those.
- The member check reads the controller's reported status, which can lag the motors. It is a best-effort repair, not a confirmation that a motor moved.
- Group member lists are read at setup and again by each member check. After you add a blind to a group in the controller's web UI, the first command to that group does not yet count the new blind as addressed, so a timed stop already pending on it can still fire. Reload the integration after editing groups to avoid this.

## [1.9.13] - 2026-11-10

### Fixed
- **A blind that ignores a group command now gets the command directly.** A controller group is a single broadcast on the motor bus, so a motor that misses it never moves and nothing reports the miss. About six seconds after a group open/close/stop, the integration and the `blinds` CLI compare each member's status with what it was before and re-send the command to any member that did not react and is not already at the target. Membership is read from the controller (`cgi/grpitm.xml`) each time. Every re-send is logged as a warning in Home Assistant and in `~/.blinds-cli.log`. The CLI's group commands now take about six seconds longer.

## [1.9.12] - 2026-11-09

### Changed
- **Release packaging**: Each GitHub release now carries a `blinds_control.zip` (built by `.github/workflows/release.yml`), and `hacs.json` sets `zip_release` so HACS installs from it. GitHub counts asset downloads, which gives a rough install count. Zips were backfilled onto every earlier release. No code changes.

## [1.9.11] - 2026-11-09

### Changed
- **Docs**: Documented that basic-auth credentials are sent as UTF-8 since 1.9.10 (previously Latin-1), and that the integration stores the controller's device-registry id for `via_device_id`. No code changes.

## [1.9.10] - 2026-11-09

### Changed
- **Auth**: The controller's basic-auth header is now built with `aiohttp.encode_basic_auth` instead of the deprecated `aiohttp.BasicAuth` (removed in aiohttp 4.0). Safe now that Home Assistant 2026.9+ (the minimum) ships aiohttp 3.14.
- **Credentials are now sent as UTF-8** (`BasicAuth` used Latin-1), matching the `blinds` CLI. ASCII usernames/passwords are unaffected; if yours has non-ASCII characters (e.g. `é`, `ü`) and the controller now rejects it, change it to ASCII on the controller.

## [1.9.9] - 2026-11-09

### Fixed
- **Config/options flow leaked an HTTP session** whenever discovery failed (wrong password, controller unreachable). The controller session is now always closed.

### Changed
- **Tests/CI**: Python 3.14 and Home Assistant 2026.10 (3.13 capped HA at 2026.2, below the 2026.9 minimum). aioresponses, which doesn't support aiohttp 3.14, is replaced by a small in-repo mock (`tests/http_mock.py`). The `via_device_id` regression test now always runs.

## [1.9.8] - 2026-11-09

### Fixed
- **A blind showing "unavailable" on Home Assistant 2026.11** (e.g. the first device, Master Bath 3) even though the controller reports it. HA 2026.9+ deprecated `DeviceInfo(via_device=...)` and, depending on the call stack, raises instead of warning, so the first entity was never added. Entities now link to the controller device with `via_device_id`.

### Changed
- Minimum Home Assistant version is now 2026.9.0.

## [1.9.7] - 2026-10-12

### Changed
- **CI**: Updated `actions/checkout` and `actions/setup-python` to v7 (Node 24), clearing GitHub's Node 20 deprecation warnings.

## [1.9.6] - 2026-10-12

### Fixed
- **CLI**: `blinds` retries transient connection errors ("No route to host") up to 3 times with a short backoff instead of failing on the first blip; HTTP errors are not retried.
- **CLI**: Basic auth no longer uses aiohttp's deprecated `BasicAuth`, and works on any aiohttp version (the previous `encode_basic_auth` replacement required aiohttp 3.14+).

### Added
- **CLI**: Per-attempt connection-failure diagnostics (timing + errno) are logged to `~/.blinds-cli.log`.
- **Tests**: `test_blinds_cli.py` covers the standalone CLI — parsing, command/group URLs, retry behavior, argv handling, and parity with the integration's device-ID logic.

## [1.9.5] - 2026-07-06

### Added
- **Integration**: Brand icons now ship inside the integration (`brand/icon.png`, `brand/icon@2x.png`) using Home Assistant 2026.3's local brand image support — the home-assistant/brands repo no longer accepts custom integration icons.

### Removed
- **Integration**: Removed unused `icon.png`/`logo.png` from the component root (Home Assistant never loaded them from there).

## [1.9.4] - 2026-07-03

### Fixed
- **Security**: The config flow no longer writes the controller password to debug logs.
- **Integration**: Device IDs now normalize `ept` to uppercase hex during discovery, so controllers reporting lowercase endpoints get correct status matching.

### Changed
- **Integration**: Refactored `NiceController` — shared XML fetching/parsing, module-level protocol constants, and quieter logging (routine operations now log at debug level).
- **Integration**: Group covers report `assumed_state`, matching Home Assistant conventions for entities without state feedback.
- **CLI/Docs**: Genericized all CLI scripts and documentation (no hardcoded controller addresses or personal device lists); removed personal setup docs; the CLI now requires `BLINDS_URL` to be set.

## [1.9.3] - 2026-06-29

### Added
- **Tests**: pytest suite covering the protocol, cover, and config-flow layers, plus a pre-commit hook that runs the suite and hygiene checks before every commit.
- **CLI**: `requirements.txt` for the standalone scripts and dependency installation in the CLI setup script.

### Fixed
- **Integration**: Hardened the `NiceController` and fixed config-flow bugs surfaced by the new test suite.

## [1.9.2] - 2025-11-25

### Fixed
- **Integration**: Removed version pin from `aiohttp` requirement
  - Home Assistant includes `aiohttp` as a core dependency
  - Version pinning caused installation conflicts in HACS
  - Now uses Home Assistant's built-in `aiohttp` version

## [1.9.1] - 2025-11-25

### Fixed
- **CLI Tools**: Enhanced error handling with specific exception types
  - Added detailed connection error messages for `ClientConnectorError`
  - Explicit timeout error handling with helpful diagnostics
  - Improved authentication failure detection (401 errors)
  - Better error messages guide users to check controller connectivity and credentials

## [1.9.0] - 2025-11-10

### Added
- Periodic device polling powered by a shared `DataUpdateCoordinator` so entities stay in sync without per-entity sessions.
- Repository-level `LICENSE` (MIT) and `CODEOWNERS` to satisfy HACS Default requirements.

### Changed
- Covers now reuse a single Nice controller instance stored in integration runtime data.
- Pinned `aiohttp==3.9.5` to ensure reproducible installs.
- README now clarifies controller group behavior and how to refresh them from integration options.

### Fixed
- Eliminated redundant HTTP sessions and manual polling logic in each entity.
- Removed unused group configuration flow/residual CLI dependencies.

## [1.8.2] - 2025-10-27

### Fixed
- **Home Assistant Integration**: Fixed disabled buttons in cover entity UI
  - Added explicit `available` property to ensure entities are always available
  - Fixed `is_closed` property to return `None` when position is unknown instead of False
  - Entities now properly enable open/close/stop buttons even before initial position update
- Updated manifest version to 1.8.2

## [1.8.1] - 2025-10-24

### Fixed
- CLI status table borders now properly align on the right side
- Fixed controller groups table column width calculations
- Corrected summary line formatting for consistent table borders

## [1.8.0] - 2025-10-10

### Added
- Group cover entity (`BlindsGroupCover`) with true concurrent commands using `asyncio.gather()`
- Real-time status polling from controller; entities set `should_poll = True`

### Changed
- Discovery switched to XML endpoint `/cgi/devlst.xml`; removed BeautifulSoup dependency
- `NiceController` provides `get_device_status()` for per-device polling
- Cover commands return immediately; positions update via polling
- Manifest `iot_class` set to `local_polling`; added icon `mdi:blinds`

### Fixed
- Clean shutdown of HTTP session via `NiceController.cleanup()` on entity removal

## [1.7.0] - 2025-10-08

### 🎉 NEW FEATURE - Groups in Integration Settings!

Groups can now be configured during integration setup and are visible in Home Assistant's admin UI!

### Added
- **Group Configuration in Setup Flow**: Create groups during integration setup
  - New "Configure Groups" step after device selection
  - Create multiple groups (e.g., "Office Blinds", "Sunroom Blinds")
  - Select which devices belong to each group
  - Groups created as proper cover entities
- **Group Cover Entities**: Integration creates actual group cover entities
  - Groups appear in Home Assistant UI as `cover.office_blinds`, etc.
  - Control multiple blinds with single open/close/stop/position commands
  - Average position displayed across all group members
  - Works with automations, dashboards, and voice assistants

### Changed
- Config flow now has 3 steps instead of 2:
  1. Controller connection
  2. Select devices
  3. Configure groups (NEW!)
- Groups stored in config entry data
- Group entities created alongside individual blind entities

### Technical Details
- `BlindsGroupCover` entity class for group control
- Groups use `asyncio.gather()` to send commands to all members simultaneously
- Group position calculated as average of member positions
- Group opening/closing state shows true if any member is moving

## [1.6.0] - 2025-10-08

### 🎯 MAJOR IMPROVEMENT - Real Position Tracking!

**Breaking Change:** The integration now reads ACTUAL positions from the controller instead of estimating based on time.

### Added
- **Real-time Position Tracking**: Integration now polls the controller for actual blind positions
- **Automatic Status Updates**: Blinds update their position from the controller every poll interval
- **Moving State Detection**: Automatically detects when blinds are opening/closing

### Changed
- **Position Source**: Changed from time-based estimation to reading `pos` attribute from controller XML
- **Polling Enabled**: Set `should_poll = True` to fetch real status
- **Faster Commands**: Open/close commands return immediately, position updates via polling
- Added `get_device_status()` method to NiceController for fetching individual blind status

### Fixed
- Blinds now show actual position instead of estimated position
- Position stays in sync with physical blind state
- Moving state (opening/closing) now reflects actual motor state

### Technical Details
- Polls `/cgi/devlst.xml` endpoint for device status
- Parses `sta` (status code) and `pos` (position) attributes
- Status codes: `00/01`=Stopped, `02`=Opening, `03`=Closing, `04`=Open, `05`=Closed
- Position: 0-100 (0=closed, 100=open), 255=unknown

## [1.5.0] - 2025-10-08

### Added - CLI Tools & Enhancements
- **Complete CLI Tools Suite**: Standalone command-line interface for controlling blinds without Home Assistant
  - `blinds` - Main CLI using friendly device names (e.g., `blinds open "MBA 3"`)
  - `send_command.py` - Standalone command sender using device IDs
  - `test_commands.py` - Command testing tool
  - `test_controller.py` - Diagnostic tool (from v1.3.0)
- **Status Command**: Beautiful table display showing all blinds status
  - Color-coded indicators (🟢 Open, 🔴 Closed, 🔵 Opening, 🟡 Closing)
  - Visual progress bars (██████████ / ░░░░░░░░░░)
  - Real-time position tracking
  - Alphabetically sorted device list
  - Summary statistics
- **Setup Tools**:
  - `setup_blinds_cli.sh` - Interactive setup script (zsh-native)
  - `blinds.zsh` - Dotfiles-ready configuration file
- **Groups Support** (Infrastructure):
  - `blinds_groups.yaml` - Group configuration file with pre-defined rooms
  - Group command infrastructure for batch operations
- **Comprehensive Documentation**:
  - `QUICK_START.md` - Complete quick start guide
  - `BLINDS_CLI_README.md` - Detailed CLI documentation
  - `DOTFILES_SETUP.md` - Dotfiles integration guide with security best practices
- Support for dotfiles workflows with multiple setup options
- Password security options (environment variables, keychain, password managers)

### Fixed
- Status table alignment (all borders now align properly)
- Column width optimization for better readability

### Dependencies
- Added PyYAML for groups configuration support

## [1.4.0] - 2025-10-08

### 🎉 FIXED - Device Discovery Now Works!

This release fixes the critical device discovery issue where no devices were being found during setup.

### Changed
- **BREAKING FIX**: Switched from HTML parsing (`/dev_list.htm`) to XML endpoint (`/cgi/devlst.xml`)
- Replaced BeautifulSoup with native Python `xml.etree.ElementTree` for XML parsing
- Device discovery now correctly finds all installed blinds from the controller

### Fixed
- Device discovery now works with Nice controllers that use AJAX to load device lists
- Properly parses device attributes from XML: address, endpoint, productName, description
- Correctly filters for installed devices only (`installed='1'`)
- Better error detection for authentication issues

### Removed
- Removed `beautifulsoup4` dependency (no longer needed)

### Technical Details
The Nice controller uses JavaScript/AJAX to dynamically load devices via XML, not static HTML tables. The integration now fetches and parses the XML directly.

### Testing
Successfully tested with Nice controller - detected all 25 installed devices including:
- Master Bedroom blinds
- Sunroom blinds (5 devices)
- Kitchen blinds (2 devices)
- Office blinds (12 devices)
- Living Room blind

## [1.3.0] - 2025-10-08

### Added
- Comprehensive debug logging throughout device discovery and authentication
- Full HTML response logging for troubleshooting
- Authentication error detection for controllers that return 200 with login page
- Connection testing method (`test_connection()`) for basic connectivity checks
- Flexible regex patterns to match different controller formats
- Enhanced HTML parsing with detailed row/cell analysis
- Diagnostic script (`test_controller.py`) to test controller connection and see raw responses
- Complete debug logging configuration in `logger.yaml`

### Changed
- Improved error messages for authentication failures
- Enhanced device discovery logging with step-by-step details
- Updated logger.yaml with full debug configuration examples

### Fixed
- Better detection of authentication failures
- More robust device pattern matching for various controller types

## [1.2.0] - Previous Release

### Features
- HTTP Controller Support
- Device Discovery
- Multi-device Selection
- Position Control

## [1.1.0] - Previous Release

### Features
- Initial HTTP controller implementation
- Basic device control

## [1.0.0] - Initial Release

### Features
- Initial release of Nice Blinds Controller integration
- Basic HTTP support
