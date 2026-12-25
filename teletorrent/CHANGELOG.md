# Changelog

## v0.4.3

- Fix: Prevent losing Telegram updates when a handler fails.
<<<<<<< Updated upstream
- Change: Updated base image from Python 3.13 / Alpine 3.23 to Python 3.14 / Alpine 3.24.
=======
- Change: Updated base image from Python 3.13 / Alpine 3.23 to Python 3.13 / Alpine 3.24.
>>>>>>> Stashed changes
- Update: Documentation

## v0.4.2

- Improve: Excluded the Jellyfin "Collections" library from the Telegram library selection keyboard.
- Improve: Automatically remove the inline keyboard after a Jellyfin media library is selected.

## v0.4.1

- Improve: Exit with a clear error message when Jellyfin is enabled but not configured or its API is unavailable.

## v0.4.0

- Change: Updated base image from Python 3.13 / Alpine 3.23 to Python 3.13 / Alpine 3.24.
- Add: Optional Jellyfin integration with media library selection in Telegram.
- Add: Transmission labels based on the selected Jellyfin library `ItemId` (`jf_<ItemId>`).
- Add: Direct `.torrent` file transfer to Transmission via RPC.
- Add: Jellyfin-disabled mode for sending torrents directly to Transmission without a label.
- Improve: Validate Transmission RPC availability during startup.
- Improve: Validate Jellyfin API availability during startup when the integration is enabled.
- Change: Removed the obsolete watch-folder workflow.
- Update: Documentation for the new workflow and configuration options.

## v0.3.7

- Changed: Replaced the legacy addon_config mapping type with app_config.

## v0.3.6

- Improve: Telegram reconnect handling without exiting after repeated errors.

## v0.3.5

- Improve: Telegram reconnect handling
- Change: Updated base image to Python 3.14 / Alpine 3.23

## v0.3.4

- Fix: minor fixes

## v0.3.3

- Modification: launch S6

## v0.3.2

- Fix: minor fixes

## v0.3.1

- Add: Logging of added torrents (name, status)

## v0.3.0

- Refactor: Full project restructuring
- Refactor: Split project into modules (core, telegram, transmission, etc.)
- Change: Switched to s6 envdir for environment handling
- Change: Removed dependency on PYTHONPATH hacks
- Improve: Stable initialization flow (s6 + bashio + Python)
- Improve: Simplified configuration pipeline

## v0.2.1

Modification: Changed the method of downloading torrent files from a folder on RPC.

## v0.2.0

- Fix: telegram bot spam error critical

## v0.1.20

- Fix: Correcting variable names
- Fix: Checking the type of a user variable

## v0.1.15

- Add: documentation

## v0.1.0

- Add: proxy support

## v0.0.1

- Add: initial alpha release
