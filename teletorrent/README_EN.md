# TeleTorrent

[Русская версия](https://github.com/alekslegkih/ha-addons/blob/main/teletorrent/README.md)

An add-on for **Home Assistant** that allows sending `.torrent` files and magnet links from Telegram directly to
Transmission.

Runs in the background and automatically processes incoming messages from authorized users.

## Features

- Add `.torrent` files via Telegram
- Add magnet links via Telegram
- Access control based on an allowlist of users
- Proxy support (`socks` / `http`) for Telegram connectivity
- Direct transfer of `.torrent` files and magnet links to Transmission via RPC
- Optional Jellyfin integration to select a media library before adding a torrent
- Assign a Transmission label based on the selected Jellyfin library's `ItemId`
- Jellyfin-free mode: when the integration is disabled, torrents are sent directly to Transmission without a label
- Home Assistant integration via events

## How it works

- The bot receives messages from Telegram and checks whether the sender is authorized.
- If Jellyfin is disabled:
  - The `.torrent` file or magnet link is sent directly to Transmission.
  - No Jellyfin label is assigned.
- If Jellyfin is enabled:
  - The bot requests the current list of Jellyfin libraries.
  - It displays inline buttons for the user to select a library.
  - After the user selects a library, the torrent is sent to Transmission with a label in the format `jf_<ItemId>`.
- The bot sends a processing result notification to the user in Telegram.
- TeleTorrent generates a Home Assistant event with the processing result and, when applicable, the selected
  library information.

TeleTorrent does not monitor torrent downloads or manage them after submission. Transmission handles the download
after the torrent has been successfully submitted.

## Configuration

### Telegram

- **token** — Telegram bot token (@BotFather).
- **user_ids** — list of allowed users:
  - **user_name** — friendly name displayed in notifications.
  - **user_id** — Telegram user ID.

### Proxy (optional)

Used when Telegram is not directly accessible.

- **enabled** — enable or disable the proxy.
- **type** — proxy type (`socks` or `http`).
- **host** — proxy address.
- **port** — proxy port.
- **username / password** — authentication credentials, if required.

### Transmission

Transmission is required for the add-on to work.

- **host** — IP address or service name of Transmission.
- **port** — RPC port (default: `9091`).
- **username / password** — credentials, if Transmission authentication is enabled.

On startup, TeleTorrent checks Transmission availability via RPC. If the connection or authentication check fails,
the add-on startup is aborted.

### Jellyfin (optional)

- **enabled** — enable or disable Jellyfin integration.
- **host** — IP address or service name of Jellyfin.
- **port** — Jellyfin port (default: `8096`).
- **api_key** — Jellyfin API key.

If `enabled: false`, TeleTorrent runs without Jellyfin and sends torrents directly to Transmission.

If `enabled: true`, TeleTorrent checks the Jellyfin API on startup. A valid `host` and `api_key` must be
configured. If Jellyfin is unavailable or the API check fails, the add-on startup is aborted.

## Common issues

### Telegram not working

- Make sure the bot token is correct.
- Check whether Telegram is accessible from your network.
- If using a proxy, verify its configuration.

### No response to messages

- Check that your `user_id` is included in `user_ids`.
- Make sure the bot is not blocked and can receive messages.
- Check TeleTorrent logs for errors during startup or message processing.

### Torrent or magnet not added

- Make sure Transmission is running and accessible at the configured `host` and `port`.
- Check that the RPC endpoint is accessible and `/transmission/rpc` is not blocked.
- Check the username and password if Transmission authentication is enabled.
- Review TeleTorrent logs for RPC errors and the torrent submission result.

### TeleTorrent fails to start because of Transmission

- Transmission is required. TeleTorrent checks RPC availability on startup.
- Make sure Transmission is running and the configured host and port are correct.
- Check the authentication settings and RPC availability.
- Restart the add-on after fixing the issue.

### TeleTorrent fails to start because of Jellyfin

- If you do not need Jellyfin integration, set `jellyfin.enabled: false`.
- If integration is enabled, make sure Jellyfin is running and accessible at the configured `host` and `port`.
- Check that the `api_key` is correct.
- When Jellyfin is enabled, an API check failure prevents TeleTorrent from starting. Restart the add-on after
  fixing the issue.

### Jellyfin is enabled, but the library list is not displayed

- Make sure Jellyfin has available libraries configured.
- Check TeleTorrent logs for errors when requesting `/Library/VirtualFolders`.
- If Jellyfin becomes temporarily unavailable, TeleTorrent will not submit the torrent to Transmission without a
  library selection. Restore Jellyfin connectivity and send the torrent again.

### Proxy error

- Verify the proxy type (`socks` or `http`).
- Make sure the proxy host and port are correct.
- If authentication is used, check the username and password.

## License

[![Addon License: MIT][addon-license-badge]][addon-license-url]

[addon-license-badge]: https://img.shields.io/badge/Addon%20License-MIT-green.svg
[addon-license-url]: https://github.com/alekslegkih/ha-addons/blob/main/LICENSE
