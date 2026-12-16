# Changelog

## v0.7.3


- Changed: Existing backups are copied immediately, provided that at least 2 minutes have elapsed since they were last modified.
- Changed: Retain the 60-second stability check for recently modified startup-scan files.

## v0.7.2

- Changed: Separate startup-scan backups from new watcher events in the copy queue.
- Changed: Skip Supervisor API polling for existing backups and wait for file stability instead.
- Changed: Avoid duplicate copies when scanner and watcher enqueue the same backup.

## v0.7.1

- Fixed: Check for the existence of a file backup.

## v0.7.0

- Changed: Updated base image to 21.1.0.
- Changed: The mechanism by which the supervisor tracks the completion of a backup creation process has been changed.
- Fixed: Bug fixes.

## v0.6.3

- Fixed: Various File Manager issues.

## v0.6.2

- Changed: Updated s6-overlay user bundle configuration.
- Improved: Updated service lifecycle configuration and code structure.

## v0.6.1

- Changed: Updated Bashio API calls.

## v0.6.0

- Changed: Updated base image to 21.0.2.
- Changed: Replaced the legacy addon_config mapping type with app_config.

## v0.5.5

- Changed: Updated base image to 20.1.1.

## v0.5.4

- Fixed: Event message view.

## v0.5.3

- Changed: Logging of ru modules.

## v0.5.2

- Fixed: Minor bug fixes.

## v0.5.1

- Fixed: Minor bug fixes.

## v0.5.0

- Added: File browser for managing backups (create folders, rename, delete, download).
- Added: Free space check before copying to USB.
- Fixed: Queue processing stability.
- Fixed: Rare race conditions in file stabilization.
- Updated documentation.

## v0.4.1

- Fixed: image.

## v0.4.0

- Removed the destination directory parameter.

## v0.3.1

- Fixed: Errors code.

## v0.3.0

- Changed: completely redesigned USB mounting logic.
- Changed: improved storage validation and device detection.
- Improved more stable copy worker with detailed transfer logs.

## 0.2.5

- Added translations.

## 0.3.0

- Support mounting by LABEL and UUID.
- Added UUID to storage detection output.
- Improved validation, mounting logic, and error handling.
- Added Home Assistant event-based notification system.

## 0.4.0

- Reworked internal service architecture (s6-rc longrun).
- Improved startup and shutdown handling.
- Reduced system log noise.
- Fixed USB mount handling.

## 0.4.1

- Fixed device resolution failure when debug mode is enabled.
- Improved stability of storage detection logic.

## 0.4.2

- Implemented storage failure detection during copy operations.
- Added automatic shutdown on USB disconnection.
- Improved copy timeout handling to prevent stalled transfers.
- Enhanced backup processing telemetry (size, duration, speed).
- Improved stabilization phase visibility during large backup creation.
