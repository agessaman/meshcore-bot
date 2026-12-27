# Changelog

## 1.3.2

### Changed

- Runs MeshCore Bot 1.3.2: replies that no longer spill a few bytes into a second message, a warning when a long bot name causes that, and `help` and `cmd` lists that show only enabled commands. The add-on itself is unchanged; see the bot's [changelog](https://github.com/agessaman/meshcore-bot/blob/main/CHANGELOG.md#132---2026-12-26) for everything in this release.

## 1.3.1

### Changed

- Runs MeshCore Bot 1.3.1: retries for weather alerts, earthquake alerts and feeds that no longer drop or repeat messages, steadier radio and MQTT broker reconnects, admin command fixes, and a Columns view on the Real-time page. The add-on itself is unchanged; see the bot's [changelog](https://github.com/agessaman/meshcore-bot/blob/main/CHANGELOG.md#131---2026-12-16) for everything in this release.

## 1.3.0

### Changed

- Runs MeshCore Bot 1.3.0: a Matrix bridge, automatic database corruption recovery, more weather providers with failover, and fewer SD-card writes. The add-on itself is unchanged; see the bot's [changelog](https://github.com/agessaman/meshcore-bot/blob/main/CHANGELOG.md#130---2026-12-06) for everything in this release.

## 1.2.0

### Added

- First release of the MeshCore Bot add-on. The sidebar opens the web viewer through Home Assistant ingress, and the viewer port can be published for access outside Home Assistant.
- Options for the radio connection (serial, TCP, or Bluetooth Low Energy), bot name, log level, and web viewer password. Empty options leave `config.ini` alone; set options override the matching keys on each start.
- `config.ini` seeded from the example on first start, custom plugins and translations in `/config/local`, and the database and configuration backups under `/data`.
