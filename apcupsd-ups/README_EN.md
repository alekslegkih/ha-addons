# apcupsd (APC UPS)

[Русская версия](https://github.com/alekslegkih/ha-addons/blob/main/apcupsd-ups/README.md)

Addon for **Home Assistant** providing an apcupsd-based service for monitoring APC UPS devices.

Runs in the background and integrates with Home Assistant for monitoring,
retrieving UPS status data, and performing safe system shutdown.

## Features

- Supports APC UPS devices via USB (apcupsd).
- Supports network connections to apcupsd running on another server.
- Performs safe system shutdown at critical battery levels.
- Minimal configuration and easy setup.

> [!NOTE]
> The available sensors and diagnostic data may vary depending on the UPS model.
> This depends on the capabilities of the specific device and the data provided by apcupsd.

## Configuration

### Shutdown host (`shutdown_host`)

If enabled, the system will be safely shut down when the UPS reaches a critical battery level.

### Battery level (`shutdown_battery_level`)

Battery charge percentage at which system shutdown will be triggered.

Example: `10`

> If not specified, the default value is used.

### Remaining runtime (`shutdown_runtime`)

Remaining battery runtime (in minutes) at which system shutdown will be triggered.

Example: `5`

> If not specified, the default value is used.

### Use USB (`use_usb`)

Determines how the UPS is connected:

- `true` — connect to a local UPS via USB.
- `false` — connect to a network apcupsd server.

### Network settings (`network`)

Used when USB is disabled (`use_usb: false`).

- `host` — IP address or hostname of the server running apcupsd.
- `port` — TCP port of the apcupsd server. Default: `3551`.

> The network server must be accessible at the specified address and port.

## How it works

Depending on the `use_usb` setting, the connection is established:

- Directly to the UPS via USB.
- To a remote apcupsd server over the network.

The addon uses `apcupsd` to communicate with the UPS.

- Retrieves UPS status data.
- Provides the data to Home Assistant.
- Initiates safe system shutdown when critical conditions are met.

## Common issues

### UPS not detected

- For USB connections, make sure the UPS is connected to the server via USB.
- For network connections, check the apcupsd server address and port.
- Make sure the network server is accessible and accepting connections on port `3551` (or the port specified in the settings).

## License

[![Addon License: MIT](https://img.shields.io/badge/Addon%20License-MIT-green.svg)](https://github.com/alekslegkih/ha-addons/blob/main/LICENSE)
