# Changelog

All notable changes to this project are documented here. The format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
semantic versioning.

## [Unreleased]

### Fixed

- Packet capture signs one MQTT auth token at a time on the radio. Brokers that renewed at the same moment overwrote each other's signing data, and one was then refused as not authorized until its next renewal.

## [1.3.2] - 2026-12-26

### Changed

- Send `help all`, `help list` or `help commands` in a DM to get every available command, split across messages when needed. In channels these requests still return one short list. Thanks to @TheRealHaoLiu for [#442](https://github.com/agessaman/meshcore-bot/pull/442).
- Command replies that run slightly over one message now drop spare spaces, blank lines or a leading emoji before splitting. `hfcond`, `solar`, `sun`, `moon`, `satpass` and command help also have a shorter form for long bot names and regional scopes.
- The Radio page shows how many bytes the node name takes from every channel message and warns above 16. `--validate-config` gives the same warning.
- The dashboard tells admins when three or more replies in a week split by a margin a shorter bot name would have covered, and how short the name needs to be.

### Fixed

- `alert`, `sports`, `joke`, `dadjoke`, `solarforecast` and `channels` size replies to the bot's real message budget instead of a fixed 130 characters. `airplanes`, `aurora` and `stats` count bytes instead of characters. Accents and emoji no longer push these replies into a second message.
- `alert` shows the first incident, cut short if necessary, instead of a bare 🚨 when it doesn't fit beside the remaining count.
- `help` and `cmd` now omit disabled commands, automatic plugins and commands unavailable in the current channel. A shortened list shows how many commands remain. If an older config still shows a fixed reply, comment out `help` and `cmd` under `[Keywords]` and reload ([#441](https://github.com/agessaman/meshcore-bot/issues/441)).
- New configs use generated command lists. The minimal example enables only its seven documented commands. `reload` and `channelpause` now honor their `enabled` settings and remain enabled by default.
- The Plugins page now shows `hacker` as off when its setting is absent, matching the command's default ([#442](https://github.com/agessaman/meshcore-bot/pull/442)).
- Asking for help with an unknown or unavailable command now keeps the suggested commands within one radio message, including translated replies.

## [1.3.1] - 2026-12-16

### Added

- The web viewer's Real-time page has a Tape / Columns toggle ([#420](https://github.com/agessaman/meshcore-bot/issues/420)). Columns splits the same feed into Commands, Packets and Messages side by side, each scrolling on its own under a sticky header with its count and tinted in its kind's color so the columns are easy to tell apart, and stacks them on narrow screens. Rows, filters, search, pause, Kept and the packet breakdown work the same in both views, the Everything/Messages/Commands lens is hidden in Columns because the columns already split by kind, the shared 300-row cap still applies, and the choice is remembered in the browser. Tape stays the default.
- `[Multitest_Command] response_format` accepts piped placeholders and filters, like the test reply and path reply prefix. A template can use the triggering message's fields (`{sender}`, `{path}`, `{hops}`, `{snr}`, `{rssi}`, `{packet_hash}` and the rest) and filters such as `if_nonempty` and `shorten`, and the Plugins page previews it against sample messages. Templates without a filter chain or quoted literal still render with `str.format` exactly as before.

### Fixed

- Feed posts, weather alerts, and earthquake alerts now resume interrupted sends without repeating chunks the radio already accepted. Chunk progress is kept in memory, so a restart sends the whole message again.
- Packet capture now reconnects each MQTT broker once when JWT renewal and the watchdog overlap. Late callbacks from a previous connection no longer change broker status.
- 32-bit ARM installs hold `ephem` at 4.2 again. A dependency update had allowed 4.2.1, which piwheels doesn't build for Python 3.11, so Raspberry Pi OS Bookworm and the armv7 Docker image would have compiled it from source.
- Database restores now log each phase, identify pending and recovery files, and explain how to recover if rollback fails.
- Admin commands now recognize DM senders added to the radio's contacts after startup. Admins on cooldown now see the remaining wait time instead of an access denial ([#421](https://github.com/agessaman/meshcore-bot/issues/421)).
- Daily forecasts ignore duplicate and superseded retries. An older fetch can no longer cancel a newer forecast's retry.
- Late radio trial results no longer change the failure count after an outage clears. A reconnect stops if shutdown begins while the previous link is closing.
- Feed delivery records the sent time and activity together. Ready feeds take turns so one backlog cannot fill the batch. Migration 26 indexes pending messages by feed to skip delayed backlogs; 1.3.0 will not start on a database that has it, so keep the pre-upgrade backup if you may need to go back.
- Failed config reloads now identify components that could not roll back and tell the operator when a restart is needed.
- Service health checks reserve one restart per service and cancel pending restarts during shutdown.
- A transport reconnect canceled before it started no longer leaves the bot stuck, ignoring every later disconnect. The pending reconnect task is now kept alive until it finishes.
- An earthquake alert the radio does not accept is retried on later polls while the quake is inside `time_window_minutes`, instead of counting as posted. A newer quake's success no longer moves the saved high-water time past an older failure, quakes with the same timestamp are each posted once, and a failed link message no longer re-sends the alert. Retry progress survives a restart.
- A weather alert the radio does not accept, or whose send fails, is retried on later checks instead of being marked seen. Retries stop after three attempts, once the alert expires, or when it leaves the NWS feed, and only accepted alerts count as delivered, so trimming the seen-alert history can no longer re-send one that is still active.
- Feeds back off after failed sends, suppress repeated errors, and retry database writes without resending accepted messages during the same run.
- Dashboard top lists keep each rank and count aligned with its name when long names are truncated.

## [1.3.0] - 2026-12-06

### Added

- Automatic SQLite corruption recovery ([#368](https://github.com/agessaman/meshcore-bot/issues/368)): at startup, before migrations run, each configured database is checked with `PRAGMA quick_check(1)`. A corrupt file and its `-wal`/`-shm` sidecars are moved to `<name>.corrupt-<UTC timestamp>` beside the database, a restore staged from the web viewer is applied or else the newest backup that passes restore validation is staged before the corrupt file is moved and then restored (found through a `<db>.backup-dir` pointer when the damaged file can't be read), and when no valid backup exists the bot starts with a new empty database. Nothing is deleted, and `[Bot] db_auto_recover = false` disables the automatic path and stops startup with the file name and manual steps instead.
- Runtime corruption detection ([#368](https://github.com/agessaman/meshcore-bot/issues/368)): a `database disk image is malformed` error during a query is logged at CRITICAL, written to `<db>.corrupt-detected`, and turns into exit status 75 so Docker, systemd, and launchd restart the bot into the startup check, which then runs the full `integrity_check`. Locks, I/O errors, and permission failures are not treated as corruption.
- `[Bot] sqlite_journal_mode`, `sqlite_busy_timeout_ms`, `sqlite_foreign_keys`, and `db_auto_recover` are now known config keys and documented in `config.ini.example`, with network-share guidance to keep databases on a local disk or use `sqlite_journal_mode = DELETE` on NFS, SMB, and NAS mounts ([#368](https://github.com/agessaman/meshcore-bot/issues/368)).
- Neighbor discovery records both directions of each link ([#386](https://github.com/agessaman/meshcore-bot/issues/386)): alongside how well the bot heard a repeater's response, it now keeps how well the repeater heard the bot's request, which the repeater echoes in its response and was previously dropped. Stored as `snr_in_sum`/`snr_in_count`/`best_snr_in`/`last_snr_in` on `neighbor_links` and `snr_in` on `neighbor_observations` (migration 25). The dashboard's one-hop neighbors show it on hover.
- Matrix bridge ([#376](https://github.com/agessaman/meshcore-bot/issues/376)): the new `[MatrixBridge]` service relays messages from mapped MeshCore channels to Matrix rooms through the Client-Server API, with comma-separated room IDs or `#alias:server` targets per channel, a background access-token check at startup that, like a 401 while sending, stops the bridge only when the token is rejected, alias resolution that retries if the homeserver is unreachable, HTML-escaped sender-prefixed `m.text` events capped at 4000 characters, stable transaction IDs across retries, per-room and overall rate limiting with a pause across all rooms on HTTP 429, and the same DM exclusion and profanity filter as the Discord and Telegram bridges.
- Weather providers are swappable. `[Weather] weather_provider` picks the forecast source (`noaa` or `openmeteo`) and the new `[Weather] alerts_provider` picks the alert source separately: `auto` (the default) uses NWS with NOAA and no alerts with Open-Meteo, `none` turns alerts off, and `nws` asks for NWS alerts whatever the forecast provider is. `wx` and `gwx` now share one request path, and a new source is a module in `modules/weather_providers/` plus one registry entry.
- `[Weather] weather_provider = eccc` adds Environment Canada's city pages from the public OGC API at api.weather.gc.ca, which needs no key: the nearest city page within 150 km answers, the search box widens from 0.3° to 1° and then 2°, and the reply follows the bot's language (English or French) with the same line shapes and units as Open-Meteo. Points outside Canada report no coverage, so `openmeteo_fallback` still applies.
- `[Weather] alerts_provider = dwd` adds German weather service warnings through Bright Sky (api.brightsky.dev), which needs no key: the point's DWD warning cell answers with its own name, the warnings are filtered to actual ones that have not expired, ranked by DWD's yellow, orange, red and violet scale, and shown in German or English with the bot's language. `wx` help credits DWD while it is selected.
- `[Weather] alerts_provider = eccc` adds Environment Canada alerts for Canada from the same public OGC API, matched to a point by warning polygon and ranked by the risk color (yellow, orange, red, or a plain statement), with the same summary and full-list formats as NWS and Meteoalarm. It works with any forecast provider, so `noaa` plus `alerts_provider = eccc` covers border towns, and `auto` picks it when the forecast provider is `eccc`.
- `[Weather] weather_provider = metno` adds MET Norway's Locationforecast as a third forecast source: worldwide, no alerts, the same reply shapes and units as Open-Meteo, with the identifying User-Agent its terms ask for (`[Weather] metno_user_agent` overrides it), coordinates rounded to four decimals, and `Expires`/`If-Modified-Since` caching per point. Local times come from the point's real time zone through `tzfpy`, which the Docker images and the installer's optional extras install (or `pip install .[tz]`), through `timezonefinder` on Nix, and from a longitude estimate when neither is installed. `tzfpy` is deliberately not in `requirements.txt`: a 32-bit Raspberry Pi OS boots a 64-bit kernel, so a PEP 508 marker cannot tell it apart from a 64-bit system and pip would attempt a Rust source build.
- `[Weather] failover_provider` (default `none`) names a second forecast provider that answers `wx` and `gwx` when the weather provider fails: a timeout after its retries, a server error, or an answer it cannot read. The reply keeps the weather provider's units and location label, multiday requests are capped at the failover's own day limit, and each failover logs one warning with the provider's error. A place outside the provider's coverage never fails over (that stays `openmeteo_fallback`), a failover that fails too replies with the weather provider's own error, and NOAA's NWS alert summary is left off a failover reply because it comes from the service that just failed. `weather_provider = openmeteo` with `failover_provider = metno` keeps answering while Open-Meteo stalls.
- `[Weather] alerts_provider = meteoalarm` adds Meteoalarm alerts for Europe, matched to a point by country polygon and warning outline and read from each alert's CAP document, with the token from `[Weather] meteoalarm_token` sent as a bearer header. The locations list is cached a day, each country's warnings ten minutes for today and an hour for the three previous days, and CAP documents until they expire. Requests go to the MeteoGate gateway by default, and `[Weather] meteoalarm_api_url` points them at Meteoalarm Direct instead. Meteoalarm data is CC BY 4.0, provided by EUMETNET members, and `wx` help credits the source when it is selected.
- `gwx` takes its forecast provider from `[Gwx_Command] weather_provider`, then its own default (`openmeteo`), then `[Weather] weather_provider`, the same rule `wx` follows with `[Wx_Command] weather_provider`. An unknown value logs one warning and falls through to the next source, so `gwx` can answer from NOAA, MET Norway or Environment Canada, and `wx` and `gwx` can use different providers at once.
- A new [Weather Providers](docs/weather-providers.md) guide covers what each forecast and alerts provider offers and where it works, how `weather_provider`, `alerts_provider`, `openmeteo_fallback` and `failover_provider` fit together, example configurations for the US, Canada, Europe and elsewhere, and fixes for common errors.

### Changed

- Weather units follow one rule for every command and provider, and WXSIM stations follow it for temperature and wind: the command's own section (`[Wx_Command]`, `[Gwx_Command]`) when it sets `temperature_unit`, `wind_speed_unit` or `precipitation_unit`, then `[Weather]`. Before, Open-Meteo and WXSIM on a global provider read `[Weather]` only, and `gwx` on other providers read `[Wx_Command]`. A value inherited from `[DEFAULT]` doesn't count as a command's own. Configurations without unit keys in those sections reply as before. The settings page shows each command's provider and unit overrides, and config validation knows them.
- `Nd` accepts 2 to 16 days with every provider, and the reply stops where the provider's forecast does. Before, MET Norway took at most `9d` and Environment Canada `6d`, and a longer request was read as part of the place name.
- `wx` and the WXSIM source lookup no longer log the station URL when they find or use a station, since a URL can carry an access token; they log the station name.
- `install-service.sh` installs the optional profanity filter (`better-profanity`, `unidecode`) and geocoding extras (`pycountry`, `us`) on every run instead of asking about each one, including `--update-venv` runs, which previously left them as they were. `--no-extras` skips them, and `--install-extras` is still accepted but no longer needed.
- Fewer SD-card writes. Every database helper opens a connection per call, and when the last connection to a WAL database closes, SQLite checkpoints the WAL into the database, syncs both, and deletes the `-wal` file, so most commits paid for a full checkpoint. The bot and the web viewer now each keep one idle connection open, so checkpoints run only when the WAL fills, and WAL connections use `synchronous = NORMAL`, which syncs at checkpoints instead of on every commit; a power cut can lose the last few seconds of writes but cannot corrupt the database. On a Raspberry Pi SD card, 500 metadata writes went from 3,855 write requests and 15.7 MB to 42 requests and 6.3 MB. `[Bot]`/`[Web_Viewer] sqlite_synchronous` overrides the level (rollback-journal modes keep `FULL`).
- packet_stream rows are committed every 2 seconds instead of every half second, matching the realtime page's 2-second poll; `[Web_Viewer] packet_stream_flush_interval_seconds` sets it, and `packet_stream_enabled = false` stops packet_stream writes for installs that don't use the viewer. A heard echo of a command reply now updates its packet_stream row in one commit instead of two.
- Web viewer libraries updated: Bootstrap 5.3.9, Chart.js 4.6.1, socket.io-client 4.8.4, Font Awesome 7.3.1, js-sha256 1.0.0, vis-network 10.1.5 and MapLibre GL 6.17.0. MapLibre GL 6 ships only ES modules, so the mesh page now loads it through `static/js/maplibre_loader.mjs`, which exposes it to the Leaflet bridge; the dark vector basemap switches in once it loads.
- `wx` with `weather_provider = openmeteo` now runs its own `[Wx_Command]` enable switch, channel check and cooldown instead of borrowing a hidden `gwx` instance's `[Gwx_Command]` settings, so the two commands no longer share a cooldown. The log line it writes at startup now reads "Weather provider set to 'openmeteo': wx answers from Open-Meteo".
- `gwx` is a normal command: it honors `[Gwx_Command] enabled`, `channels`, `aliases` and cooldown like every other command instead of always running, and its class moved from `modules/commands/alternatives/wx_international.py` to `modules/commands/gwx_command.py` as `GwxCommand`.
- `wx` and `gwx` share one `get_weather_for_location(location, location_type, forecast_type='default', num_days=7, message=None, using_companion_location=False)` signature. A plugin that called `gwx`'s old form, `get_weather_for_location(location, forecast_type, num_days, message)`, now passes a location type second (`"city"` for a place name).
- The Open-Meteo forwarders on `gwx` (`get_open_meteo_weather`, `format_tomorrow_forecast`, `format_multiday_forecast`, `metric_distance`, and the `temperature_unit`, `wind_speed_unit`, `precipitation_unit` and `weather_model` properties) are deprecated in favor of `cmd.provider` and emit a `DeprecationWarning`; they are removed in 1.4.
- `[Plugin_Overrides] wx = wx_international` is deprecated in favor of `[Weather] weather_provider = openmeteo`, and logs one warning. It still works as before: `wx` answers from Open-Meteo (and `failover_provider`, as any command does) with `gwx`'s triggers and channels, whatever `[Wx_Command] enabled` or a provider setting says, and the default `gwx` isn't loaded beside it. The `wx_international` module stays for compatibility; its `GlobalWxCommand` is now a subclass of `GwxCommand` that is always enabled and ignores the provider settings in favor of Open-Meteo, and `modules.commands.wx_command.GlobalWxCommand` still imports it.

### Fixed

- The settings page no longer sends `[DEFAULT]` keys to the browser. Each plugin card's raw "Other config values" listed every key inherited from `[DEFAULT]`, so a secret set there, such as `meteoalarm_token`, reached the browser in plaintext on every command and service card even though typed password fields were masked. Raw values, repeating blocks and key/value tables now list only the keys a section sets itself, and saving a card no longer copies an inherited `[DEFAULT]` value into the section, which used to freeze it there so later `[DEFAULT]` edits stopped applying. Typed fields still show a value inherited from `[DEFAULT]`, since that's what the bot reads, and a different value saved for one is written as a real override. The Telegram bridge's bot token, the webhook secret token, the MQTT weather broker password and the Forecast.Solar API key are now password fields, so their values, inherited or not, never reach the browser either. A PacketCapture broker whose `mqttN_enabled = false` comes from `[DEFAULT]` now shows as disabled, so saving the card no longer turns it back on.
- Multi-part channel messages sent through `send_channel_messages_chunked` (including oversized replies split by the channel length guard) no longer lose chunks after the first when a per-channel rate limit (`[Channels] channel_rate_limits`) is configured for that channel. Chunk 1 recorded a send on the channel limiter and chunk 2 was then rejected by that same cooldown; continuation chunks now skip the per-channel rate-limit check while still enforcing it on chunk 1 and keeping TX spacing between chunks.
- NOAA weather alert pushes ([#410](https://github.com/agessaman/meshcore-bot/issues/410)) no longer link to a raw `.cap` XML file. The NWS feed publishes each alert's CAP file as its `alternate` link, which the parser took for a web page; CAP and XML links are now recognized by type and suffix and point to the readable alert at api.weather.gov. Alert pushes also prefer the alert's own text (the `* WHAT...` sentence, or the headline) over a link, falling back to the shortened link only when there is no usable text. The push is sized in UTF-8 bytes to the alerts channel's real budget, which accounts for the bot's name and a regional flood scope, so an alert no longer spills into a second message.
- Weather lookups honor Canadian province abbreviations and country qualifiers. Queries such as `wx Victoria, BC` and `wx Victoria, CAN` search in Canada. If a qualified lookup fails, the bot reports that it could not find the location.

- A `path` reply that needed two messages could go out as three. The path command split its reply to the channel byte budget but didn't count the `...` marker it appends to each split part, so a part that nearly filled the budget went over once the marker was added and the send layer split it again with its own `(1/2)`/`(2/2)` numbering. The split now leaves room for the marker.
- Weather temperatures, wind speeds, gusts and visibility now round to the nearest whole number (halves away from zero) instead of being cut off. `gwx` and `wx` on Open-Meteo showed 36.9°F as 36°F and −0.9°C as 0°C, NOAA's dew point and visibility were cut off the same way, and the newer providers rounded halves to even, so 2.5°C showed as 36°F instead of 37°F.
- Weather replies and the weather service are now fully translated in German, Spanish, French, Dutch, Polish and Portuguese (and, through them, Canadian French and Brazilian Portuguese). The weather descriptions, daily forecast and rain alert messages, unit lines, alert time formats and `wx` subcommand help fell back to English before; Polish also lacked the compass directions.
- `pytz>=2026.2` is now required, so `[Bot] timezone = America/Vancouver` and the weather providers' local times follow British Columbia's permanent UTC−7 instead of falling back to PST for its winters.
- On the mesh map with the dark vector basemap, clicking the map now clears a selected node's highlight. The basemap draws into its own layer over the map, so the click never reached the check that cleared it, and only the popup closed.
- The `neighbors` DM command could find no neighbors when the scheduled cycle found several ([#385](https://github.com/agessaman/meshcore-bot/issues/385)). The discover request went out right after the bot's reply, while nearby repeaters, the same ones discovery asks, were still repeating the request and the reply, so they could miss it or answer into the echoes. The command now waits `[Neighbors_Command] settle_seconds` (default 5, 0 to 30) before discovery.
- The mesh graph's Neighbors Only view drew no links ([#386](https://github.com/agessaman/meshcore-bot/issues/386)). Every confirmed-neighbor link ends at the bot's own radio, which is a companion and so never appeared in the node list. The radio is now a node of its own, named from its contact row or `[Bot] bot_name` and placed from its contact row or `[Bot] bot_latitude`/`bot_longitude`; without a position it appears in the graph view only. It is drawn as an ink diamond, and path edges never attach to it by prefix.
- Confirmed-neighbor edges no longer show the same SNR in both directions. The bot-to-neighbor edge now carries the neighbor's own reading of the bot; links recorded before this release have no reading for that direction and show none instead of borrowing the other one ([#386](https://github.com/agessaman/meshcore-bot/issues/386)).
- The Nix flake builds again on current nixpkgs. openmeteo-sdk pins `flatbuffers==25.9.23` exactly and nixpkgs now ships 25.12.19, so its runtime dependency check failed; the flake relaxes that pin ([#352](https://github.com/agessaman/meshcore-bot/issues/352)).
- The Nix package now installs `apscheduler`, `aiosqlite` and `flask-compress`. Without `apscheduler` the bot exited at startup with `No module named 'apscheduler'`, and the web viewer sent uncompressed responses without `flask-compress`; a test now fails if `requirements.txt` gains a package the flake doesn't install ([#352](https://github.com/agessaman/meshcore-bot/issues/352)).
- The web viewer started by the bot (`[Web_Viewer] auto_start`) can import the bot's dependencies when they come from a launcher wrapper rather than the interpreter's own site-packages, as on Nix, where it failed with `No module named 'flask'`. The viewer subprocess now inherits the bot's import path ([#352](https://github.com/agessaman/meshcore-bot/issues/352)).
- Database backups are now validated with `PRAGMA quick_check(1)` before pruning ([#368](https://github.com/agessaman/meshcore-bot/issues/368)): a newly written backup that fails the check, or a partial one left by a failed backup run, is removed and recorded as an error, and older backups are kept instead of being rotated out behind a bad copy.
- Docker troubleshooting no longer tells users to delete `-wal`/`-shm` files or to tar a live database, both of which could lose committed transactions ([#368](https://github.com/agessaman/meshcore-bot/issues/368)); the docs now stop the container before copying database files and explain automatic corruption recovery.
- Restoring a database no longer leaves stray `-wal`/`-shm` files beside the staging and pre-restore temp names, and nightly backups are written in rollback-journal mode so checking them doesn't leave sidecars in the backup directory ([#368](https://github.com/agessaman/meshcore-bot/issues/368)).
- `gwx`, and `wx` with `weather_provider = openmeteo`, retry an Open-Meteo forecast request that stalls. Each attempt waits up to 6 seconds for a reply and a stalled request is tried up to three times, where before a single 10-second timeout answered "Error fetching weather data from Open-Meteo" even though the next request a minute later usually worked.

## [1.2.0] - 2026-11-14

### Added

- Home Assistant add-on in `homeassistant/meshcore_bot`. Add `https://github.com/agessaman/meshcore-bot` as a repository in the add-on store. Options set in the add-on configuration override the matching `config.ini` keys on each start. Options left empty leave those keys alone. The web viewer opens from the sidebar. The image is `ghcr.io/agessaman/meshcore-bot-ha` (amd64 and aarch64).
- `[Web_Viewer] ha_ingress` (default `false`) serves the web viewer through a Home Assistant ingress panel: requests from the Supervisor's proxy skip the password login, and links and Socket.IO traffic use the ingress path. When no `web_viewer_password` is set, the viewer fails closed: requests that do not come through the Supervisor get 403 (JSON under `/api/`) until a password is set, while the sidebar panel keeps working.
- **Nth and last weekday of the month in `[Scheduled_Messages]` keys.** The day-of-month field now accepts APScheduler's positional expressions with `-` (or `_`) standing in for the space that would otherwise split the crontab fields: `0 19 last-fri * *` is the last Friday, `0 19 4th-tue * *` the fourth Tuesday, and `0 19 1st-tue,3rd-tue * *` the first and third—patterns recurring nets need and plain 5-field cron cannot express, which previously forced a hand-rolled day-of-month list that drifts across months of different lengths. Expressions without one of these prefixes are passed to APScheduler untouched, so standard crontab keys parse as before. **One existing key changes meaning:** APScheduler read `last` as a prefix, so a key written as `0 19 last-fri * *` before this release ran on the last day of the month; it now runs on the last Friday, as written. A malformed ordinal (`last--fri`, `lastfri`, `last-fri/2`) and a positional day combined with a day-of-week (`0 19 1st-tue * mon`, which never fires) are now rejected instead of quietly falling back, and any schedule with no run left is reported instead of listed as scheduled. Positional expressions are valid only in the day-of-month field; `0 19 * * last-fri` is rejected.
- **Optional `start=` / `end=` date bounds on `[Scheduled_Messages]` values**, for a schedule that should only run over a date range: `0 19 last-fri * * = start=2027-01-01 end=2027-03-31 Public:Winter net`. They sit on the value rather than the schedule key, ahead of the channel and keyed with `=`, so they never collide with the `:` separating channel from message and a body mentioning `start=` is never misread as a bound. Either may be omitted and order does not matter; the end date is inclusive of that whole day. A schedule with no runs left is skipped at startup with a log line saying why, and the web viewer's schedule page gains start/end pickers, shows a bounded entry's window and marks an exhausted one **Finished**.
- **Every other week in `[Scheduled_Messages]`**: `week=` on the value takes an ISO week-number expression, so `0 20 * * tue = week=*/2 Public:Net` runs on alternate Tuesdays without the three-week gap `1st-tue,3rd-tue` leaves when a month has five. `week=2-53/2` is the other alternation. In a 53-week year the odd setting runs two weeks running at New Year.
- The web viewer's schedule editor has a **One day a month** option (the 2nd Wednesday, the last Friday, the last day) and a **Weeks** setting for every other week, and opens an existing entry in whichever option reproduces it exactly instead of always in Advanced. An invalid schedule's error now says what is wrong with it. Scheduled messages have their own docs page.
- Packet capture status messages include the radio's packet counters, as meshcore-packet-capture's do: `packets_received` and `packets_sent`, plus the firmware's own `recv`, `sent`, flood/direct counts and `recv_errors`. Dashboards that show an observer's packet counts had none for the bot.
- Repeater watch ([#353](https://github.com/agessaman/meshcore-bot/issues/353)): pick the repeaters you look after on the new **Settings → Repeater Watch** page, and the bot reports when one goes quiet. A watched repeater is offline once it has gone `offline_after_hours` (default 24) with no advert and no relayed traffic. Relaying is matched by public key, or by a 2- or 3-byte prefix no other repeater shares. One notice goes out when it goes offline and one when it is heard again, to any mix of channels, DMs, Discord and Telegram. The bot only judges silence it was listening for: the clock restarts after a long downtime or a radio outage, and checks pause while the bot hears no node at all, so a fault on the bot's own radio isn't reported as every repeater going down. The page shows each watched repeater's last advert, last relay and quiet time against the threshold, plus recent outages. Settings live in `[Repeater_Watch]` and apply without a restart. Off by default.
- Web viewer, fresh install: until the bot has heard anything, the dashboard shows one panel instead of a grid of empty boxes, saying what the station is doing (listening, starting, or not running), what fills in first (nodes, then paths and hops, then one-hop neighbors), and, for admins, links to Real-time and Radio settings. Real-time's empty tape says how long the bot has been listening ("Listening since 2:28 PM (12 min) · nothing heard yet") and, after ten minutes with nothing, where to look.
- Web viewer recovery notices: when the bot starts running again or the radio reconnects, answers again or comes back online, a notice says so with how long it was down ("Radio back online at 2:23 PM · offline for 42 min, since 1:41 PM") and dismisses itself. Real-time records these, and dropped live links, as dividers on the tape. A dropped link's divider says whether the reconnect's replay covered the gap or which span isn't shown, and the 10-minute spark draws an uncovered span as unknown.
- Real-time looks up the packet behind an older message or command when you open its row. On load the page replays the newest 50 messages and the newest 50 packets, and packets reach back far less, so older rows used to show only "packet not on the tape". Opening one now fetches that packet's receptions from the bot's log (new admin endpoint `GET /api/packets/by-hash/<hash>?near=<epoch>`), and the row fills in its route, path, receptions and Inspect bytes. If the packet isn't in the log (it keeps 3 days), the detail says so.
- Real-time has an RX lamp on its receiver strip that lights as each packet arrives (dark under reduced motion), and the dashboard's New nodes tile names the newest arrival ("newest: N7JMV-BEACON-RP · 7 hops · 1h ago").
- `[Weather] openmeteo_fallback` (default `false`, only with `weather_provider = noaa`): `wx` answers a place outside NWS coverage from Open-Meteo, in `gwx`'s format and `wx`'s units, instead of replying with an error. Current conditions, `tomorrow`, `Nd` and `hourly` fall back; `wx <place> alerts` there replies that alerts are not available. Only NWS's no-coverage answer triggers it, not timeouts or server errors, and the point is remembered for 24 hours so later requests skip NWS. It's also in the web viewer's `wx` settings.
- `[Weather] always_show_location` (default `false`): when `true`, `wx` and `gwx` name the place in every reply a place is found for (`Lake Stevens, WA: …`), including ZIP codes and cities in the bot's own state or country, instead of only when the name adds information. The name takes message length from the forecast, and a ZIP code costs one extra reverse lookup. It's also in the web viewer's `wx` settings.
- `gwx <place> hourly`: the next hours from Open-Meteo, packed into one reply like `wx`'s NOAA hourly forecast (time, condition, chance of precipitation, temperature, wind), in the configured units and translated. `gwx` listed `hourly` in its help but read it as part of the place name. `wx` with `weather_provider = openmeteo` gets it too.
- Web viewer admin role when `web_viewer_password` is set: Dashboard, Contacts, Mesh Graph and (when the multibyte monitor is on) Multibyte are readable anonymously; Real-time, Radio, Config, Logs, and all mutating APIs require an admin session. Real-time's live Socket.IO streams (and `/api/channels`) can expose decrypted traffic and channel keys, so the page redirects anonymous visitors to the login page and drops out of their navigation instead of showing them an empty page.

- `[Weather_Service] weather_alerts_enabled` (default `true`) turns the NOAA
  weather-alert polling loop off on its own. Alert monitoring previously started
  unconditionally with the service, so the only way to stop it was to disable
  `[Weather_Service]` altogether and lose daily forecasts, rain nowcasts, storm
  detection and the weather commands with it. Set it to `false` where another
  source already feeds alerts to the mesh, or outside the US where NOAA has no
  coverage—the service does stop polling on its own once the API reports that,
  but this skips the attempt entirely. `poll_weather_alerts_interval` is ignored
  when it is off, and the toggle is exposed in the web viewer's Plugins page.

- The web viewer's Plugins page now covers every setting the plugins read, not just the older ones. New fields: `greeter`'s dead-air delay, defer-to-human and name fuzziness; `trace`'s base timeout, attempts and retry delay; `stats`' `collect_stats`; `path`'s `geographic_scoring_enabled`; `wx`/`gwx`'s `use_bot_location_when_no_location` (in `[Weather]`); `rain`'s window, threshold, amount, probability, temperature, cache and ZIP lookup options; the path-byte requirement for `test` and `multitest`; API timeouts for `sports` and `worldcup` plus `worldcup`'s cache time; `cmd_reference_url`; `feed`'s `allow_private_urls`; the webhook's `rate_limit_per_minute`; the weather service's rain-nowcast tuning and lightning watch box; packet capture's decoding, observer name and log rotation; `flood_scope`, external-only and Discord/Telegram targets for the earthquake, prefix-collision and World Cup services; and every World Cup service setting, which had no form at all. The `wx` card now has the shared `[Weather]` temperature, wind and precipitation units (which also drive `gwx`, `rain` and the weather service) next to its own `[Wx_Command]` overrides, which default to "Same as [Weather]" and can be set back to it; the overrides used to show `fahrenheit`/`mph` even when unset. Packet capture brokers gain username, password, topic prefix, per-broker JWT timings and a per-broker "Publish decoded" that defaults to following the service-wide setting. The prefix-collision service's `notify_on_prefix_bytes` is a list, as the service reads it (`2,3`), instead of a single number that refused a list. `feed`'s `allow_private_urls` shows the `[Feed_Manager]` value it inherits when it has none of its own. The greeter's form shows the greeting and mesh-info format it actually uses when they are unset. Webhook URLs, bot tokens and channel keys are masked like other secrets.
- Template fields on the Plugins page have a `{ }` button that opens a reference of the placeholders the field takes; clicking one inserts it at the cursor. It covers `test`'s `response_format`, `path`'s `reply_prefix`, the greeter's greeting, per-channel greetings and mesh-info format, `multitest`'s `response_format`, the MQTT weather `json_template` and the `[Weather]` high/low temperature formats, and says which fields take placeholders only. For `test` and `path`, which take pipe filters, it also lists the filters (`hops_min`, `pathbytes_min`, `prefix_if_nonempty`, `if_nonempty`, `shorten`) with an example each. Every template field previews as you type, with each message's size in bytes. `test` and `path` render against three sample messages (a 3-hop 2-byte path, a 3-hop 1-byte path and a direct message), which makes a conditional's effect visible before saving, such as `{path_distance|prefix_if_nonempty: | Dist: }` printing `Dist: N/A` on a direct message. The other fields show what their plugin would do with a mistake: a misspelled placeholder in a greeting means no greeting at all, in the mesh-info format the greeting goes out without mesh info, in `multitest` the default format goes out instead, and in the MQTT weather template a format spec such as `{humidity:.0f}` fails the whole reply when the station leaves that reading out. Each greeting part and each channel's greeting is shown as its own message, and a `channel_greetings` fragment the greeter would skip is marked. A blank field previews what the plugin falls back to, including `[Keywords] test` for a blank `test` format, and previews use the saved settings that shape the output (multitest's path layout, the MQTT length limit). Plugin authors can mark their own template fields with `template_spec` (see `docs/develop-command-scripts.md`).
- `{path_names}` placeholder for `[Test_Command] response_format` and `[Keywords]` replies: the route as short repeater names, `BlackHls▸KalamaSum▸KelsoG3` instead of `a1b2,c3d4,e5f6 (3 hops)`. Only a hop on a 2- or 3-byte path whose prefix has a single recent repeater, or a collision resolved with at least `path_names_min_confidence` (default 0.9), gets a name; every other hop keeps its hex prefix. Names are compacted to fit one message: emoji, filler words and callsigns dropped (`N7JMV-EVERETT-RP` → `Everett`), CamelCase, place-word abbreviations, then vowels and letters as needed. `[Path_Command] path_names_max_name_length`, `path_names_max_bytes`, `path_names_separator` and `path_names_min_confidence` tune it.
- Packet capture's guide and `config.ini.example` include a working waev.app MQTT broker: `mqtt-a.waev.app` on port 443 over TLS websockets, with a one-hour JWT (TTL 3600, renewal 3500). The example leaves it commented out on the next broker slot. Brokers are read from `mqtt1` upward, and a missing `mqttN_server` ends the list, so a config that already uses brokers 1–4 puts the same keys on `mqtt5`.

### Changed

- The Docker healthcheck reports whether the bot's event loop is alive instead of whether PID 1 exists. The bot touches `<db_path>.heartbeat` every 30 seconds and `python3 -m modules.healthcheck` fails once it is more than two minutes old. An offline radio does not make the container unhealthy. The add-on image inherits the check and points it at `/config/config.ini` through `MESHCORE_BOT_CONFIG`.
- `[Multitest_Command] response_format` can now use the triggering message's `{sender}`, `{connection_info}`, `{path}`, `{hops}`, `{hops_label}`, `{timestamp}`, `{snr}`, `{rssi}` and `{packet_hash}` besides multitest's own `{path_count}`, `{paths}` and `{listening_duration}`. A template that uses a pipe filter or a quoted literal is rendered by the same engine as `[Test_Command] response_format` and `[Path_Command] reply_prefix`, so it can chain `|pathbytes_min:N`, `|hops_min:N`, `|prefix_if_nonempty:L`, `|if_nonempty:L` (alias `if_notempty`) and `|shorten` (alias `shorten_url`) — for example a packet link that disappears, label and all, when RF correlation found no hash: `{packet_hash|if_notempty:"https://scope.example.net/#/packets/{packet_hash}"|shorten}`. Such a reply is rendered off the event loop, since `shorten` makes a blocking HTTP call. Every other template still renders with `str.format` exactly as before (`{{`/`}}`, format specs such as `{path_count:03d}`, `\uXXXX`, and the default reply on an unknown placeholder); a template that mixes that syntax with filters stays on `str.format` and logs a warning. A template containing an emoji (or any other non-latin-1 character) no longer leaves its `\n` literal. The web viewer's Plugins page previews it against the same three sample messages as the `test` reply, with whichever engine the bot would use, so a filter's effect is visible before saving.
- Web viewer colors: the dashboard's payload mix gives each packet type the same color as the multibyte chart instead of a color by rank, and the role mix gives each role a fixed color matching the Mesh page. Real-time's channel dots use 20 colors that avoid the status red, amber and green, and up to 20 channels never share one. Real-time rows show SNR before the hop count so it survives on a phone, a repeated packet lights only its count instead of the whole row, and the dashboard says "1 client" and uses American spelling throughout.
- The web viewer serves all of its front-end libraries itself (Bootstrap, Font Awesome, Socket.IO, Chart.js, Leaflet, MapLibre GL, maplibre-gl-leaflet, vis-network, js-sha256) along with the login page's fonts, instead of loading them from jsDelivr, cdnjs, unpkg and Google Fonts, so every page works on a LAN with no internet. Only map tiles still need it. The Content-Security-Policy now allows no CDN hosts. Chart.js and js-sha256 load only on the pages that use them, and Moment.js is no longer loaded. The library versions are pinned in `scripts/web-vendor/package.json`; Dependabot opens pull requests for security fixes and new releases, a workflow adds the regenerated files to them, and CI fails if the vendored files don't match the lockfile.
- On phones and tablets, web viewer controls are sized for touch (44px buttons and fields, 36px small controls, 24px checkboxes and switches), card headers wrap their controls instead of squeezing the title, and the radio offline and zombie banners are shorter. Desktop layouts are unchanged.
- Web viewer banners show when the radio went offline or zombie in your own time zone with its age (`Oct 15, 7:42 AM · 2 days ago`) instead of a raw UTC timestamp.
- The Mesh Graph colors edges by how recently they were heard in one magenta-rose hue that fades with age (under 24 hours, 1–7 days, 7–30 days, older), with a "Last heard" legend, instead of green, amber, orange and red without one. Room servers are teal instead of the status green, a selected node or traced path is ringed or drawn in ink instead of amber, and a selected node's links are blue (incoming), orange (outgoing) and violet (both ways). Hot-connections mode keeps its viridis colors. Legends, popups, tooltips and map controls follow the map's own light/dark toggle, popup labels pass contrast, and switching that toggle in graph view no longer reruns the graph layout.
- Realtime's dark-theme message bubbles are soft tints instead of solid navy, green and purple, and packet rows drop their colored side stripes (the type badge already shows the type).
- The web viewer's Real-time page is one tape of what the radio heard instead of three panels. Each row is one transmission: a packet, the channel message decrypted from it and a command it triggered share a row, joined by packet hash, and the bot's reply hangs under it with how many times a repeater was heard echoing it back. A packet heard more than once is one row with a count ("heard ×4") and the SNR and path of each reception when opened. A strip at the top shows whether the bot is listening or the radio is offline, when it last heard a packet, the packet rate and the last 10 minutes of traffic. The tape holds still while you read it: Pause (or `P`), scrolling down, a resting mouse pointer or keyboard focus queue new rows behind an "N new" button. Rows can be kept (safe from the 300-row limit and from Clear), filtered to messages or commands, by packet type and channel, or searched (`/`) by sender, text, repeater prefix or hash. Color helps scanning without standing in for words: each packet type has its own icon in the color the dashboard's packet-type chart uses for it, decoded messages get a stronger tint, and the bot's commands and replies are violet (a solid robot chip on the command, a washed panel for the reply). History replayed when the page opens sits under a "Heard before you opened this page" divider. Advert names and group-text messages on channels with a configured key are decoded in the browser, and say so. Command rows now carry `trigger_packet_hash` and, once a repeat is heard, `reply_packet_hash`; replayed rows carry `stream_ts` and `replayed`. On a phone the strip is one line, the filters sit behind a Filters button and the byte breakdown opens full-screen.

- `MessageHandler` no longer keeps a pending-message list for RF correlation. Its entries were only marked as matched and pruned, never read, while every received packet scanned and pruned the list. The one effect it had stays: a channel message with no RF log row yet waits 100 ms and looks again. Two channel messages that reached that wait in the same millisecond with the same packet prefix could get each other's RF row, since the list keyed them alike; each now looks up its own. Removed with it: `store_message_for_correlation`, `correlate_message_with_rf_data`, `cleanup_old_messages`, `try_correlate_pending_messages`, the `pending_messages` attribute and `PendingMessageEntry`. `[Bot] message_correlation_timeout` still bounds how old an RF row can be and still match a channel message by its contents; its comment in the example configs said otherwise and now says that.
- `wind_speed_unit = kn` (knots) now works for `wx`, `gwx` and WXSIM sources, as it already did for the weather service. The commands rejected it and fell back to mph, so one setting gave knots in the service's forecasts and mph in replies.
- Weather replies in German, Spanish, French, Dutch, Polish and Portuguese no longer fall back to English for `gwx`'s weekday abbreviations, "feels like", the hourly and custom-source "not available" replies and the MQTT weather errors (both `wx` and `gwx`). Wind directions in `wx`, `gwx` and the weather service use local letters, `wx`'s multi-day weekday letters are translated like `gwx`'s, the "forecast not available" and formatting-error replies are translated, and the `wx`/`gwx` help describes cities, coordinates and the forecast options instead of ZIP codes only (`NO`/`SW` in German, `SO`/`NO` in Spanish and French, `ZW` in Dutch, `L` for east in Brazilian Portuguese); Polish keeps the international letters. Russian gains the two new "not available" replies.
- `gwx` names the place in its reply only when that adds information, as `wx` does. A city in the configured `[Weather] default_country` (and, in the US, `default_state`) is no longer prefixed with its own name, which leaves more of the message for the forecast; a city elsewhere still is (`Paris, FR: …`). Coordinates, including the sender's or bot's own position, are named when a place is found for them; a failed lookup no longer shows the coordinates cut into a fake "city, country" label. ZIP codes are not named, which also saves a reverse-geocoding request.
- `gwx` with no location now forecasts the sender's (or the bot's) own coordinates, as `wx` already did. It used to reverse-geocode them to a town name and then forecast that name, which moved the forecast to wherever the geocoder put the town and cost three or four Nominatim lookups instead of one. The reply's location label still comes from a reverse lookup.
- `wx` (NOAA) now follows `[Weather] temperature_unit` and `wind_speed_unit`, as `gwx` already did. NOAA replies were always in °F and mph, and station dew point, visibility and gusts were converted to °F, miles and mph whatever the configuration said. With `temperature_unit = celsius` the bot now asks NOAA for metric data (temperatures in °C, also in the forecast text it reads highs and lows from) and shows visibility in kilometers; wind speeds and gusts are converted to `wind_speed_unit` (mph, kmh or ms). The default units are unchanged, so a bot on Fahrenheit and mph keeps getting °F and mph (its station gusts change only through the fix below). `[Wx_Command]` unit settings still override `[Weather]` for `wx`; the example config now comments them out, since a copied `temperature_unit = fahrenheit` there would keep `wx` in Fahrenheit after switching `[Weather]` to Celsius.
- `gwx` can be used in scheduled messages (`{cmd:gwx Paris}`), like `wx`. It was not marked safe to render, so the placeholder expanded to nothing, although `{cmd:wx ...}` already ran `gwx` when `weather_provider = openmeteo`.
- The footer's MeshCore link now points at the official site, meshcore.io.

### Fixed

- The bot refuses to start when another instance is already running against the same database, and names that instance's PID. Two instances on one radio evicted each other from single-client companion servers in an endless reconnect loop. The lock is a `<db_path>.lock` file beside the bot database and is released by the OS when the process exits, so a killed bot never leaves a stale lock behind.
- SIGTERM and Ctrl-C now stop a bot whose terminal has gone away. The shutdown handler printed before setting its flags, and a print to a closed terminal raised `OSError`, which swallowed the signal and left a bot that only `kill -9` could stop.
- A bot started from a terminal now shuts down when that terminal closes. SIGHUP was always treated as a config reload, so the bot kept running unattended. SIGHUP is still a reload under systemd, launchd, Docker, and `nohup`, and when sent by hand while the terminal is open.
- The web viewer now exits when the bot that launched it is gone. A bot killed with `kill -9` on a manual run left the viewer holding its port, and the next start could not bind it. The bot passes its PID as `--exit-with-parent`; a viewer started on its own is unchanged. A bot-launched viewer no longer uses the Werkzeug reloader in debug mode.
- The systemd unit and the Debian package start the bot with the new `--wait-for-lock` flag. A service that found another instance running exited three times inside the start limit and stayed `failed` after the other instance stopped. It now waits for the lock and takes over.
- A failed radio connection at startup now retries with the same exponential backoff as a dropped connection (`[Connection] reconnect_max_retries`, `reconnect_delay_seconds`, `reconnect_max_delay_seconds`; `reconnect_max_retries = 0` retries forever) instead of exiting at once, so a radio that is not ready yet after a reboot can come back without burning the Home Assistant watchdog's restarts. The web viewer keeps serving while the bot waits. The bot exits with status 1 only when `reconnect_max_retries` runs out, so launchd and the watchdog restart it; a shutdown signal while it waits stops cleanly with status 0.
- Incoming channel commands were handled twice after the bot had been up for a while on a BLE radio, so each command got two replies and the second copy of a cooled-down command was dropped. A reconnect could overlap another reconnect and subscribe to the same link twice. Relinks now run one at a time, a connection finishes setup only on the radio instance it opened, subscribing on an instance that already has handlers does nothing, and a channel or direct message repeated within 5 seconds is dropped ([#364](https://github.com/agessaman/meshcore-bot/issues/364)).
- MQTT weather sources (`wx custom.mqtt_weather.*`) in `json_template` mode no longer put a long Celsius value on air: the default template rendered `61.3°F (16.27777777777778°C)`. I now round `{temperature_c}` to one decimal, matching the precision of the °F reading, so it reads `16.3°C` (and 31.95°F reads `0.0°C`, not `-0.0°C`). Format specs such as `{temperature_c:.0f}` still work, and a missing reading still renders as empty rather than failing the template.
- The Nix flake builds again on current nixpkgs. The locked meshcore-cli (1.3.11) caps `bleak` below 2.0 and nixpkgs now ships 3.0.2, so its runtime dependency check failed; the flake relaxes that one pin ([#352](https://github.com/agessaman/meshcore-bot/issues/352)).
- The weather service's Blitzortung lightning feed backs off when the broker keeps dropping it: 5 seconds after a drop, doubling to 5 minutes, and back to 5 seconds after a connection that lasts a minute. It used to reconnect every second, logging two lines each time ([#362](https://github.com/agessaman/meshcore-bot/issues/362)). It only logs "Connected" once the broker accepts the session, says why it is reconnecting, and gives each connection its own client ID. Strikes inside `blitz_area_*` also reach the lightning handler now. They arrive on the MQTT library's own thread, where scheduling the handler failed and was logged only at debug level, so they were dropped. Strikes that arrive while an alert is being sent are kept for the next count instead of being cleared with the batch.
- The web viewer's Email & Notifications panel has an "Allow a local or private-network SMTP server" checkbox. `allow_local_smtp` is stored in the bot database, not `config.ini`, and no control set it, so a local relay such as Postfix could not be used for the nightly email or radio alerts ([#361](https://github.com/agessaman/meshcore-bot/issues/361)).
- A repeater heard twice in a row no longer posts two "new repeater" messages to Discord and Telegram. The prefix-collision service decided to announce a key and only recorded that key after the posts returned, so a second NEW_CONTACT while the first post was still in flight sent again (and the same gap double-posted a prefix-collision alert onto the mesh, which the bridges delivered twice). It now records the key before it sends.
- The greeter's warmup (`rollout_days`) runs once, the first time the greeter starts. A restart more than a day after the previous warmup ended used to open another one, and anyone who spoke during it was marked greeted and never welcomed. Ending a warmup, or it expiring, no longer starts a new one on the next boot.
- A greeting that is not actually sent no longer leaves the person marked greeted. That covers a send that fails, and a dead-air wait that ends while channel replies are paused. The next message tries again. A wait canceled because someone else mentioned them still counts as greeted. Name fuzziness now catches a typo of the new user's name during that wait; previously it only ran when the exact name was already in the message, and could then reject that exact mention.

- The greeter sends its welcome when `dead_air_delay_seconds` is greater than 0. It marked the new user as greeted before the wait, then the delayed sender saw that mark and skipped the message, so the user was recorded as greeted and never welcomed. The mark still stops a second message during the wait from starting another greeting. A wait canceled because someone else mentioned them, or because channel replies are paused, still sends nothing. Anyone already recorded as greeted by this bug stays that way until marked ungreeted.

- The web viewer no longer reports an all-clear it can't back up. The dashboard strip showed a green "Online · radio ok" and Real-time a green "Listening" whenever the viewer answered, even with no bot running. Both now show one verdict from the bot's 30-second health heartbeat, its radio link and the offline and zombie flags, and `/api/banner-status` reports `bot_running`, `bot_last_seen`, `bot_started` and `radio_connected`. Uptime shows a dash while the bot isn't running.
- Dashboard change chips no longer show a day the bot recorded nothing as a 100% drop on every tile. When either compared day has no packets, adverts or messages, the chips stay neutral and a note names the day.
- Clearing the radio-offline flag or restarting after a zombie state no longer overwrites the banner, which used to come back with the stale success message if the radio dropped again on the same page.
- The web viewer works better with screen readers and the keyboard. Every page has a main landmark and a "Skip to content" link, decorative icons no longer leak glyphs into heading and button names, headings follow one outline (the dashboard gains a level-one heading, stat numbers are no longer headings), every dialog is named by its title, a lost or restored connection to the bot is announced, and the Logs stream can be focused and scrolled from the keyboard. The Mesh map's shapes no longer add about 120 unlabeled Tab stops, and the map and graph say that they are visual only and where the same information is in text. Tag chips and Multibyte's filter buttons now pass contrast in both themes. axe-core reports no violations on any page in either theme.
- The Real-time byte breakdown split multibyte paths in the wrong place. It sliced the path by hop count, so with 2- or 3-byte hops part of the path showed as payload; it now uses the path's byte count and shows the raw path-length byte with its hops and bytes per hop. It also named route types 0 and 2 the wrong way round (0 is transport flood, 2 is direct), and Real-time's channel decryption often never started because the key store was built before the decoder had loaded.
- Web viewer messages (saved, starred, errors) appear in one floating stack at the top right, or along the bottom on a phone, instead of being inserted at the top of the page and pushing it down (Contacts) or piling on top of each other (Radio, Feeds). Contacts' row actions keep their own colors and button outlines (gold star, blue info, teal location, red delete) so they're easy to tell apart, its stat tiles read in their own colors (contacts blue, adverts teal, new devices in their role colors), Real-time's filter lenses take the colors of what they show (messages blue, commands the bot's violet) with Pause filling when it's on, and the byte breakdown's segments are fuller tints.
- Contacts reads more cleanly: stat counts are grouped (`257,052`) and no longer break mid-number or mid-word, device roles are tinted chips in data colors shared with the activity chart instead of status-lamp amber and green, SNR, distance, bytes/hop and advert counts are plain readings, and each row's actions are quiet icons that take their color on hover (a starred contact shows a filled star). The hop count that opens a contact's paths is a real button, so it works from the keyboard. The paths list says how many paths this radio has heard instead of naming a database table, pluralizes hops and sightings, shows path bytes in the theme's text color and marks the primary path without a green badge; on a phone it opens full-screen. Advert data wraps instead of running off the side of its window, phone cards label their distance and SNR and leave out what isn't known, and the phone sort menu keeps its full label.
- Real-time decodes multibyte packets correctly in the browser. Its bundled `@michaelhart/meshcore-decoder` was 0.2.7 or older and read the path-length byte as a plain byte count, so on a packet with 2- or 3-byte hops the byte breakdown showed the wrong header (group text as `Custom`), a path split into single bytes and garbage payload fields, adverts on the tape could get a garbled name, and group text on those packets never decrypted. The bundle is rebuilt from 0.4.0 (from my fork, which brings it in line with current firmware: hop count and hash size from the path-length byte, encrypted PATH payloads, GRP_DATA and MULTIPART, region transport codes, and the firmware's packet hash); `scripts/meshcore-decoder-browser/build.sh` rebuilds it from a pinned commit of the fork, and the unused `meshcore-browser.min.mjs` is gone. The byte breakdown also reads its header from the byte on the wire and its path and payload from the bot's own decode, uses the 16-character packet hash the tape and search use, labels byte ranges correctly when transport codes come first, spaces paths by hop and payloads by byte so they wrap between bytes on a phone, explains the path-length byte's bit layout, and falls back to a plain copy when the browser blocks the clipboard over plain HTTP. Its colors now come from the theme (it had its own bluish dark palette) and its byte segments use the dashboard's data colors as tints instead of the status lamps.
- Real-time's SHA-256 library is served from the viewer itself instead of cdnjs, so channel decoding works without internet.

- The web viewer no longer shows Radio Offline for good after a restart. The bot wrote the offline flag only when it changed, so a `true` left by an earlier run stayed in the database while the new run sent normally, and the banner never cleared. The bot now records its own state at startup, before the viewer starts.
- Web viewer keyboard and screen-reader access: contact columns sort from the keyboard and announce their sort order, plugin cards and Realtime packet details open with Enter or Space, and every button and form field on every page has an accessible name (about 300 Plugins settings fields were announced without one).
- Web viewer text contrast: status colors used as text (amber, cyan, green, red), muted text, outline buttons, code, log levels and badges now pass WCAG AA in both themes. The worst cases were the dashboard's Gone Quiet count and Contacts' 7-day counts at 1.6:1 and 2.0:1.
- Web viewer text no longer drops below 0.7rem (Realtime timestamps were 9.3px), monospace text uses one font stack, and `/config` no longer scrolls sideways on a phone.

- Place names in `wx`, `gwx` and other location replies are in the bot's `[Localization] language` (falling back to English) instead of each place's local language: `gwx Tokyo` named the place `千代田区, JP` rather than `Chiyoda, JP`, which also took more of the message. Nominatim was never told a language. `[Localization] place_name_language` changes it: `local` keeps each place's own name as before, and a language code picks another language. Reverse lookups are now cached per language, so addresses cached before in local languages are looked up again (unless `local` is set).
- Reloading the config (from the web viewer, the `reload` command or the admin API) no longer fails when any value contains a bare `%`, such as `% RH` in an `[MqttWeather] json_template`, which `config.ini.example` documents as fine. The reload check expanded `%` interpolation on every value, although those values are read raw and startup accepts the same file, so every reload was rejected and changes saved from the web viewer only took effect after a restart. Such values are now named in a warning and the reload goes ahead.
- `sports` reads `[Sports_Command] api_timeout`. The example config documented it, but the ESPN timeout was fixed at 10 seconds. The Plugins page's MQTT weather payload, staleness and length limits now match the ranges the service clamps them to, so the form no longer accepts a value the service quietly replaces.
- Saving a blank MQTT weather `json_template` on the Plugins page now saves the default template. It saved an empty one, so with `output_mode = json_template` every MQTT weather reply said no message had been received yet.
- Clearing a number on the Plugins page now removes the setting instead of saving `key =`, which made the plugin fail to load (a blank float or int raises in configparser rather than falling back to the default). The weather service's lightning watch box also needs all four `blitz_area_*` corners now: with only some set it failed to start, and now it logs a warning and leaves lightning detection off.
- The Telegram bridge no longer logs "Failed to stop service" at shutdown when it is enabled without an `api_token`. It disabled itself before setting up the state `stop()` uses, so stopping it raised `AttributeError`. The Discord bridge had the same gap when neither aiohttp nor requests is installed.
- `trace` no longer gives up on a reply that is on its way. Each attempt listened only for its own tag, so when the first trace's reply arrived after its timeout, the retry had already replaced it and the reply was dropped; on a mesh where repeaters wait a second or more before forwarding, a three-hop trace always failed. A reply to any attempt now counts until the last attempt times out, and one that arrives during the retry delay ends the trace without sending again. The timeout defaults are now 2.0 s base and 1.5 s per hop (were 1.0 s and 0.5 s, about 2.5 s for three hops); a config that sets them keeps its values.
- Repeat counts for the bot's own messages (the web viewer's command log, the DARC MoWaS retry check) count the bot's own packets. A sent message was matched to the first packet the radio heard within 30 seconds, whatever it was, so on a busy mesh it usually took someone else's packet: its repeats were counted as the bot's, and the bot's real repeats were not. A channel message is now matched only by a packet that decrypts on the same channel to the radio's name and the same text, a DM by a direct message addressed to the recipient from the bot, and a trace by its tag. The repeat counts are written to the database off the event loop, and each repeat no longer adds an entry to Python's import path.
- A successful `trace` now adds its links to the mesh graph, as `[Trace_Command] update_graph_one_byte` and `update_graph_two_byte` (both on by default) describe. The bot's own prefix was read from a radio attribute meshcore_py doesn't provide, so it was always unknown and every trace's graph update was skipped; it now comes from the radio's reported public key, at the trace's hash width. `update_graph_two_byte` was never read: 2-byte traces followed `update_graph_one_byte`, and now follow their own setting.
- A new contact's route comes from its own advert. NEW_CONTACT took the route, packet hash and signal data from whichever of the last ten received packets came first, usually a different node's message or advert, and wrote that route into the contact's `out_path` (sent to the radio with `auto_manage_contacts = bot`), the mesh graph and the observed paths. It now uses the first copy heard of the advert NEW_CONTACT reports, matched by public key and advert timestamp, and leaves the mesh graph and observed paths to the advert packet itself, which already recorded them (a correct match was counted twice). With `auto_manage_contacts = bot`, a companion is still added to the radio once its advert has been tracked: the add was skipped whenever the packet hash had been seen before, which the correct hash always has.
- `wx`'s default reply no longer leaves out the Tomorrow part when NOAA forecasts exactly 0° for it. The Tomorrow part checked the temperature for truthiness, so 0 counted as missing (Today and Tonight already accepted it, as does `wx tomorrow`).
- `wx` no longer answers "Error fetching weather data" when NOAA's Tonight period has no temperature or short forecast. The Tonight part of the reply was built only when the period had both, but its details were still added and appended either way, so the reply failed on a missing variable or, after a night-time Today part, sent that Today part twice. A Tonight period without them is now left out, as Today and Tomorrow already were.
- `gwx` (and `wx` with `weather_provider = openmeteo`) labels the current conditions by whether the sun is up at the location, using Open-Meteo's `is_day`. Before 06:00 the reply said "Tonight" next to today's high and low and a "Tomorrow" that was really the day after, so at 5:58 am it read like last night's forecast. Between midnight and sunrise it now says "Overnight", as NWS does; "Tonight" runs from sunset to midnight; and a dark 06:30 in October or a light 18:30 in June is no longer mislabeled. Clear skies at night show 🌙 instead of ☀️, in hourly forecasts too (each hour by its own `is_day`), and tomorrow's part names its weather ("🌫️Foggy", not just "🌫️") when it fits.
- `wx hourly`, `gwx tomorrow`, `wx 5d`, `wx alerts` and other options given without a location now apply to the location the command falls back to (a custom default source, the sender's position, `default_city`, the bot's position); they showed the usage text, and `wx alerts` looked up a place called "alerts". A custom source named like an option (`custom.wxsim.hourly`) still answers as that source. `wx <place> alerts` stops when its first message is refused instead of sending the rest of the list. With `[Weather]` units and no `[Wx_Command]` override, `wx` also no longer logs a notice to move the unit settings into `[Wx_Command]` on every reply.
- `wx tomorrow` (NOAA) fits its reply into one message. It ignored the length budget, so a day with long condition names ("Chance Showers And Thunderstorms" for both periods) went out as two messages. It now leaves out wind, the night period's first, and then the night period itself when that is what it takes. `gwx tomorrow` ignored its budget too; it now leaves out the precipitation amount, gusts, wind, the precipitation chance and then the description, in that order.
- `wx` and `gwx` no longer send the second part of a reply on its own. When the per-user rate limit refused a forecast, the weather alert that follows it still went out, since follow-up parts skip that limit; now a refused first part ends the reply, for multi-day forecasts too. A multi-day forecast that fits one message once its blank lines are dropped also no longer skips the rate limit, and the command now reports a failed send instead of always reporting success (to the web viewer's command log and to queued commands' stats), custom default sources included. A scheduled `{cmd:wx ...}` or `{cmd:gwx ...}` no longer waits out the TX pacing between a forecast and its alert: with a long `bot_tx_rate_limit_seconds` that wait outlasted the render timeout and the whole reply was lost.
- `wx` reads more of NOAA's forecast wording. Its precipitation chance ("Chance of precipitation is 60%.") and gusts ("with gusts as high as 25 mph") never matched, so the 🌦️ and 💨 details were missing from real forecasts; they now appear. Highs and lows below zero ("Low around -5.") and Fahrenheit values under 20 were rejected, so cold forecasts lost their high/low; they are now read.
- `wx` weather alerts no longer stop working for every location after one request for a place NOAA does not cover. A "no coverage" reply from the NWS alerts API (any point outside the US) switched alerts off for the rest of the bot's run, so after someone asked about a city abroad, US alerts silently disappeared from `wx` replies. The weather service's alert polling had the same latch. Both now remember a point without coverage for 24 hours (rounded to about a kilometer, at most 256 points) and keep asking NWS about every other point.
- Weather and location commands accept a position on the equator or the prime meridian. The companion lookup skipped any contact with a zero latitude or longitude (only 0,0 means "no position"), and city geocoding (shared by `wx`, `gwx` and the other location commands) rejected a geocoded zero coordinate. Coordinates passed between steps are now written in fixed decimals, so a value like 0.00001 is no longer formatted as `1e-05` and geocoded as a place name.
- Weather forecasts are dated by the location, not by the bot's clock. On a bot whose clock is in another time zone (a server on UTC, or a bot answering for a distant city), `wx`'s tomorrow and multi-day forecasts could start a day late, `wx`'s hourly forecast could list an hour that had already passed, and `gwx` labeled the current period Today or Tonight, and the multi-day lines' weekdays, by the bot's time. Both commands now take today's date and the time of day from the forecast itself (NOAA's period start times, Open-Meteo's local times). `wx`'s multi-day forecast also keeps holiday-named NOAA periods ("Columbus Day"), which it used to skip, and `gwx 7d` shows seven days instead of six: it asked Open-Meteo for seven days counting today and then left today out.
- `wx`'s gust reading from the nearest weather station is no longer about 3.6 times too high. NOAA reports station gusts in km/h, and `wx` converted them as if they were meters per second, so a 36 km/h (22 mph) gust showed as `💨80`. Gusts are now converted from the unit NOAA declares with them. A forecast period at exactly 0° is also no longer dropped from tomorrow's and the multi-day forecast (it was taken for a missing temperature, which `temperature_unit = celsius` makes common).
- `gwx` no longer invents weather when Open-Meteo leaves out current conditions. A response without them was shown as clear skies at 0° and 0% humidity, and a single null field (humidity, wind, gusts, feels-like) failed the whole reply. A missing current temperature now gets the usual "could not fetch" reply, and other missing current fields are simply left out of it.
- `gwx`'s extreme-weather warnings now work in Celsius, in metric wind units and in other languages. They were found by searching the finished, translated reply text: a temperature was only recognized when followed by °F (so `-10°F` read as 10, and Celsius replies never warned), the wind number was read off the direction label whatever its unit and called mph, and translated direction letters hid it entirely. The warnings now use Open-Meteo's own numbers and weather codes from the same request, converted to °F and mph for the existing thresholds (95°F, 20°F, 30 mph sustained wind), with the same warning text. The high-wind warning shows the speed in the configured wind unit, like the reply it follows (it used to say `mph` whatever the unit, and Polish said `km/h` whatever the unit). Open-Meteo's heavy-thunderstorm code (97) was missing from gwx and the weather service: it now shows as "Heavy T-Storm" with ⛈️ and warns like the other thunderstorm codes, instead of an unknown condition.
- A custom weather source (`custom.wxsim.*` or `custom.mqtt_weather.*`) asked for `hourly` or `alerts` now says that option is not available for it. WXSIM sent its current conditions instead, and `wx <mqtt alias> alerts` geocoded the alias as a city. `gwx <place> alerts` says the same rather than geocoding "<place> alerts". `wx`'s hourly lines show the full 16-point wind direction (`NNW2` instead of `NN2`), and WXSIM forecasts keep a high or low of exactly 0° (it read as missing); `gwx` now also logs a warning for a stale WXSIM forecast, as `wx` does.
- Weather condition emojis and wind directions are more accurate. `wx` gave "Partly Cloudy" and "Mostly Cloudy" the plain cloud (the "cloudy" check ran first) and showers with thunderstorms the rain emoji; they now get ⛅ and ⛈️, and any forecast that mentions thunderstorms gets ⛈️, even one that starts sunny. A forecast that mentions rain or snow along with cloud ("Chance Rain Showers then Mostly Cloudy") now gets the rain or snow emoji instead of the plain cloud. `gwx` converted wind degrees to the compass sector that starts below them instead of the nearest point, so 22.5° read NE and 241° SW; it now names the nearest of 16 points (NNE, WSW) with the same arrows as `wx`.
- A superscript or circled digit in a command argument no longer crashes the command. `wx`, `gwx`, `dice`, `roll`, `repeater` and the feed `regex:`/`regex_cond:` functions checked `str.isdigit()`, which accepts characters like `²`, and then called `int()`, which rejects them: `wx seattle ²` raised before the command's error handling and got no reply, and `dice ²` / `roll ²` failed the same way. They now check `str.isdecimal()`, so such arguments are read as text (part of the location, an invalid die, or part of the regex pattern); ASCII and other decimal digits work as before.
- `gwx` multi-day forecasts no longer fail when the forecast runs out early. Open-Meteo returns 16 days but fills the ones past the model's horizon with nulls (the last one or two by default, nine with `weather_model = icon_seamless`), and the first null day made the whole reply the multi-day error, so `gwx 15d` failed for London and Reykjavik and `gwx 7d` failed under shorter-range models. The forecast now ends at the last day with data. A null precipitation probability no longer breaks the tomorrow forecast or the default reply either, and a tomorrow with null temperatures reports that it is not available.
- `wx` shows wind directions properly. NOAA reports them as 16-point abbreviations (`WNW`, `SSE`), which `wx` only recognized as full words, so they fell through to a fallback that kept the first two letters and no arrow: `💨WN2` for a 2 mph west-northwest wind. They now keep all their letters with the nearest arrow (`↖️WNW2`).
- A service plugin that does not start because it is not configured (Discord or Telegram with no channels, the map uploader with no key) is no longer restarted every 5 seconds with a warning each time. The health check restarted any service that was not running, and the restart counted as a success, which cleared its backoff. A service that does not start, or is still unhealthy after a restart, now waits out `service_restart_backoff_seconds` before the next try, so one that was only waiting for the radio still recovers. A restarted packet capture or map uploader service also gets its background work back (`stop()` left a shutdown flag set that `start()` never cleared), and the map uploader keeps logging to the bot's log file after a restart. The DARC MoWaS service no longer stops the whole bot when its port is taken (werkzeug called `sys.exit`), and no longer reports itself healthy when it could not listen. Restarts also no longer subscribe a service to radio events a second time: services never unsubscribed in `stop()`, so after a restart packet capture published every packet twice and the Discord, Telegram and prefix-collision services handled every event twice.
- `wx` and `gwx` no longer drop the weather-alert message that follows current conditions, `alert all` no longer drops its later parts, the earthquake service no longer drops the link it posts after an alert, and an announcement's "sent" confirmation is no longer dropped. Those follow-up messages went through the reply rate limiter (`rate_limit_seconds`, 10 s by default) a few seconds after the first part had used it, so they were refused. Separately, `bot_tx_rate_limit_seconds` now spaces concurrent transmissions too: each send waited for the limit and only recorded its transmission after the radio confirmed it, so two replies (or a reply and a scheduled message) running at the same time both passed the check and went out back to back. A send now claims its slot when the wait ends.
- `[Bot] dm_min_ack_timeout = nan` now falls back to the 8-second default. NaN failed both the negative check and the 60-second cap, so it reached the DM retry loop as an unbounded ACK wait.
- A delivered DM is no longer reported as failed because its ACK came back after the bot stopped waiting (#290). Each attempt waited 1.2 times the radio's `suggested_timeout`, which the firmware derives from the packet's airtime and hop count with well under a second of fixed allowance, so on fast presets a zero-hop attempt gave up after about 1.3 seconds, before the recipient's ACK delay and the radio's TX queue had even played out. Webhook DMs then returned an error for messages the recipient had. New `[Bot] dm_min_ack_timeout` (default 8 seconds) sets a floor on each attempt's wait; an ACK still ends it at once, so successful sends are no slower, but a DM that is never acknowledged now takes at least 24 seconds to report failure with the default three attempts. Values are capped at 60 seconds. Set it to 0 for the old behavior.
- A radio that rejects `set_flood_scope` is now reported. The check compared the reply's `EventType` to the string `"ERROR"`, which never matches, so a rejected regional scope (the message then goes out at whatever scope the radio holds) and a rejected restore to global flood (the radio stays pinned to the region for every later send) were both silent.
- Reverse geocoding for contact adverts no longer blocks the bot. `track_contact_advertisement`, background geocoding, the repeater scan and the geolocation backfill called rate-limited Nominatim synchronously from async code, so every other task (command replies, sends, the mesh reader) stalled for the length of each lookup, including the rate limiter's sleep. These calls now run in a worker thread. Advert tracking decides whether to geocode before its write block and re-checks the duplicate-packet guard inside it, so concurrent adverts still cannot double-count.
- Radio-offline state no longer latches until a restart. After `radio_offline_threshold` send timeouts the bot suppresses every outbound send, but the only thing that cleared the state was a successful send, so it never cleared. It now behaves like a circuit breaker: when a health probe gets an answer, the next outbound send (a scheduled message, interval advert or reply) goes out as a single trial while everything else stays suppressed. If it goes out, the state clears; if it fails, the bot waits for the next answered probe. Scheduled sends that report failure no longer count as successes. The offline alert email goes out once per outage, not on every failed trial. The web viewer's "Clear Offline Flag" now works too; the viewer runs in its own process, so its button only wrote the database, and the bot now picks that up within 30 seconds.
- Database migrations are applied atomically again. The runner wraps pending migrations in one transaction and rolls back on failure, but nine migrations used `executescript`, which commits implicitly first, so a failure partway through left every earlier migration (and its `schema_version` row) committed. Migrations now run their SQL statement by statement inside the runner's transaction, and a migration that tries to manage the transaction itself is refused; the resulting schema is unchanged. One consequence: the database write lock is now held for the whole pending-migration run rather than released after each script, so a long index build at startup blocks other writers until all migrations finish.
- Region warnings sent with `delivery = channel` now go out at the bot's configured channel scope instead of always at global scope (#306). They were forced to global flood on the belief that a sender with no region could not hear a scoped message, but a companion radio accepts a regional flood whatever region it has set itself, so the override only meant a bot with `outgoing_flood_scope_override` set flooded the whole mesh to tell someone not to. The warning now follows `[Region_Warnings] flood_scope`, then `flood_scope.<channel>`, then `outgoing_flood_scope_override`, and is sized for the regional overhead when it applies. Set `[Region_Warnings] flood_scope = *` to keep the old behavior.

- The web viewer login no longer redirects off-site after sign-in. The `next`
  check let `///host` and `/\host` through, which browsers treat as another
  origin.

- Channel messages are now sized to 155 bytes of `"<name>: <text>"` instead of 160. The firmware encrypts 5 header bytes ahead of the text in 16-byte blocks, so 155 fills the 160-byte block exactly, while the last 5 bytes up to 160 added a whole extra block of airtime. This applies to command replies, chunked webhook and scheduled messages, and the web viewer's limits. The scheduler now uses the shared `channel_body_limit` instead of its own copy of the arithmetic.

- Bot names longer than 28 bytes no longer produce channel messages the firmware truncates. The body budget had a 130-byte floor that ignored the name, so a long name pushed the framed text past the firmware's 160-byte limit and the end of the message was cut off. `CHANNEL_BODY_FLOOR` is now 32 bytes and only applies to names over 121 bytes.

- The `rain` command trimmed its reply by character count against a byte budget, so an emoji-dense forecast (🌧️ ☀️ ⚠️ plus an em dash) overran it by 20-odd bytes while measuring as a fit. It now trims in UTF-8 bytes. `REGION_DEFAULT_NOTE` is also shorter (63 bytes to 33), and the note is appended only when it fits whole rather than being cut mid-word. `truncate_to_bytes` moved from `region_warning` to `utils`, where any command can reach it without importing a feature module.

- Splitting a long message no longer cuts a link in half. A whitespace boundary
  can never land inside a link, so the exposure was the hard-split fallback—text
  with no break opportunity before the link, such as CJK (no spaces at all)
  or a punctuation-joined `"…40mph|https://…"`. The boundary now retreats to where
  the link starts so it travels whole in the next part. A link too long for a part
  of its own still has to be cut; that is logged as a warning naming the link,
  since the remedy is to shorten links before sending rather than a code change.
  Both the DM and channel split paths get this, as does the webhook.

- `gwx`/`wx` NOAA forecasts no longer overrun the RF frame by the width of their
  location prefix. `get_weather_for_location` formatted the forecast body to the
  full byte budget and then prepended `"City, State: "`, so the assembled reply
  could exceed the frame by the prefix's own length—17 bytes for
  `"Lockhart, Texas: "`, 26 for `"Williamson County, Texas: "`. The prefix is now
  reserved out of the budget before the body is formatted, floored so a long
  county name cannot starve the forecast. The alert text, which is sent as its own
  message without a prefix, keeps the full budget.

  This surfaced as an emoji-dense forecast being split into two mesh messages
  despite looking well under the limit: the budget is 160 UTF-8 **bytes** less the
  `"<botname>: "` prefix, and `°F`, `☀️`, `💨`, `💧`, `👁️` and `📊` each cost 2–7
  bytes, so a 124-character forecast measured 152 bytes. Before the channel length
  guard landed, that message was dropped by the radio instead.

  The international `gwx` path (`wx_international.py`) already reserved its prefix
  but measured it with `len()`; it now measures UTF-8 bytes, so a non-ASCII city
  name such as `"München, DE: "` is charged what it actually costs.

- Webhook posts longer than one mesh frame are split across several channel
  messages instead of being handed to the radio whole. `[Webhook]
  max_message_length` truncated at 200 characters, but a MeshCore channel body
  only holds the firmware's 160-byte text limit less the `"<botname>: "`
  prefix—about 130 bytes, and 143 for a 15-byte bot name. The device dropped the
  oversized payload without emitting the event the send waits for, so
  `send_channel_message` burned all three of its `no_event_received` retries
  (~45s), returned 500 to the caller, and left the transport stalled long enough
  for the poll to read it as dead and bounce the radio. Each reconnect cleared
  the channel cache, so a retry then failed differently, with
  `Channel 'x' not found`. `max_message_length` is now documented as a cap on
  the total text accepted per request rather than a single-message limit, and a
  successful response reports the part count: `{"ok": true, "parts": 2}`.

- `command_manager.send_channel_message` grew the central length guard that
  `send_dm` has had all along: a body over the RF budget is split to fit and sent
  as several messages rather than put on the air undeliverable. Any caller—a
  service, a scheduled broadcast, a plugin—could previously wedge the radio
  this way. The shared budget lives in the new `channel_body_budget`, which
  accounts for the bot name in UTF-8 bytes and for the extra header bytes a
  regional flood scope costs (including one resolved from
  `flood_scope.<channel>` or `outgoing_flood_scope_override` after the caller
  hands the body over). A split's parts are tagged `" (1/2)"`, `" (2/2)"` and so
  on, since a mesh does not guarantee delivery order and nothing else
  distinguishes a continuation from a standalone post. The suffix is reserved out
  of the same byte budget as the body, and because reserving it can force one
  more part—and crossing ten parts widens the suffix again—the reservation
  iterates until it covers the count it produced. A message that fits in one part
  carries no suffix.

## [1.1.0] - 2026-09-20

### Added

- Region-code monitoring and an optional automatic warning to senders whose
  channel messages carry no regional flood scope (#279). The bot classifies
  every channel message it hears as scoped, global (unscoped) or unknown and
  tallies the result per channel per day, which costs no airtime and is on by
  default. A new `Settings -> Region Warnings` page in the web viewer shows how
  much unscoped traffic the mesh actually carries before any decision to spend
  airtime on it.

  Warnings themselves are off by default and start in dry run, where every
  decision is logged and consumes the same cooldowns and daily cap it would
  when live, so the log is a true preview rather than an upper bound. A sender
  must send `min_unscoped_messages` confirmed-unscoped messages, and the
  warning is fenced by a per-sender cooldown, a mesh-wide cooldown and a daily
  cap, all read from the database so a restart cannot release a burst. Warnings
  fire only on positive RF evidence of an unscoped FLOOD; a message the radio
  could not classify is never warned about. Channel-delivered warnings are sent
  at global scope, because a scoped reply could not reach someone outside the
  region. Configure it in `[Region_Warnings]`; retention is governed by
  `[Data_Retention] region_warning_retention_days`.

  A channel sender is a display name, not an identity—MeshCore's channel
  messages carry no public key—so DM warnings only go to a name the radio
  already holds a contact for, and a message with no `Name: ` prefix is counted
  but never warned. Warnings dropped for want of a contact are counted and
  shown on the page, so a bot that keeps no contacts reports that rather than
  showing an empty log beside a status card claiming it is sending.
  `docs/region-warnings.md` says all of this plainly rather than implying the
  bot knows who it is talking to.

- The Radio page's Node Settings card now reads and writes the radio's own
  **Default Region Scope** (#283), beside the path hash size. This is the
  firmware setting (`NodePrefs.default_scope_name` / `default_scope_key`) the
  radio falls back to for any send the bot does not scope itself. Firmware
  without the setting is reported as not having answered rather than shown as
  an empty field, and a stored key that is not the stored name's hash is
  flagged, because the radio routes by the key and the name beside it is only a
  label. Clearing it sends the firmware's own bare-frame form rather than the
  meshcore library's reset helpers, none of which can clear the field: `None`
  raises, `""` earns ILLEGAL_ARG, and `"*"` only works through a padding
  off-by-one. The card says plainly that the bot leaves the radio in
  forced-unscoped mode after any scoped send, so this default stops applying
  until the bot scopes another one.

- A **Region Scopes** card on the web viewer's Radio page sets the bot's own
  regional flood scopes (#283), so `[Channels] flood_scopes` and
  `outgoing_flood_scope_override` no longer have to be edited by hand. It
  writes `config.ini` and queues a hot config reload, then polls that reload and
  reports what the bot actually did—including saying plainly when nothing
  picked the change up. Scope names are normalized on save the way the bot
  normalizes them (`west` becomes `#west`), and a name containing `,`, `%` or an
  inner `#` is refused before anything is written, because those are the three
  characters that do not survive a trip through a comma-separated INI value read
  with interpolation on. Per-channel `flood_scope.<channel>` entries are listed
  read-only beside the default, since they are the reason a channel can ignore
  it.

- `docs/develop-command-scripts.md` walks through writing a command plugin that
  integrates correctly with the bot framework, including developing against
  `[Bot] local_dir_path` (#259).

- `[Hello_Command] include_sender` (default off) names the user the hello reply is
  answering, so a busy channel can tell whose greeting the bot picked up (#292). The
  mention takes the place of the random human descriptor, keeping the translated
  sentence intact, and is dropped when it would push the reply past the channel body
  budget. DMs are unaffected.

- `generate_website.py` accepts `--link-css URL` and `--embed-css FILE` to layer
  custom CSS on top of the built-in style chosen with `--style` (#288). Embedded
  CSS is appended to the page's `<style>` block, keeping the page a single file;
  a linked stylesheet loads after it, so both override built-in rules of equal
  specificity. Both flags also apply to `--sample` pages, and an unreadable
  `--embed-css` file stops generation with an error. See
  `docs/command-reference-website.md` for examples and the CSS class reference.

- Add the `contact` command (#293), which replies with the bot's own contact
  card so a user can add the bot and DM it without waiting for an advert. Useful
  for bots that do not advertise. Enabled by default; disable with
  `[Contact_Command] enabled = false`.

- `generate_website.py` now lists the local commands installed under
  `[Bot] local_dir_path` and omits commands disabled in the configuration file
  (#287). It also reads the `<local_dir_path>/config.ini` overlay the way the
  bot does, which is where the settings UI saves a local plugin's state, and it
  resolves a command's section and legacy `enabled` aliases through the bot's
  own helpers, so `[Jokes] joke_enabled = false` is honored rather than silently
  ignored.

- Local commands and local services (dropped into `local/commands` and
  `local/service_plugins`) now appear in the web viewer's Plugins settings page
  alongside the built-in ones, tagged with `source: "local"`. Settings edited
  there route to `local/config.ini` rather than the base `config.ini`, matching
  the local overlay the bot already merges at startup via `[Bot] local_dir_path`
 —a section already tracked in the base config keeps saving there. The web
  viewer previously only read/wrote against `config.ini`, so any local plugin
  settings actually stored in the overlay were invisible and unsavable from the
  UI (#272).

- `[Test_Command] distance_unit` (`auto`, `km`, `mi`) for `{path_distance}` and
  `{firstlast_distance}` (#275). `auto` (the default) follows the reply language:
  miles for `en` / `en-US`, kilometres for every other locale, including `en-GB`,
  which shares the English catalog but not US units. Repeater-selection distances
  stay in kilometres; only the printed placeholders convert.

- `password` field type for a plugin's `settings_schema`, so a secret like
  a password for a command renders masked in the web viewer's Plugins page
  instead of as plain text (#273). It validates and serializes exactly like `str`
  (the value is still stored in plaintext in `config.ini`); the masking is a
  UI concern only. The plaintext secret never reaches the browser: the view
  blanks the value and reports only `has_value`, matching the key-name
  redaction already used elsewhere, and the field renders as a
  `type="password"` input with a show/hide toggle. When a value is already
  saved the field shows a `(saved—enter new value to change)` placeholder
  and leaving it untouched keeps the stored secret, so an edit elsewhere on
  the form does not blank it.

- Localized proactive weather messages (daily forecasts, rain nowcasts, weather
  alerts) via `services.weather_service.*` translation keys. `WeatherService` now
  uses the bot's `translator` instead of hardcoded English strings, so proactive
  outputs respect the configured `language` setting—the same mechanism already
  used by `wx`, `gwx`, `rain` and other commands.

- Russian (`ru`) translation for the full bot UI, including all weather service
  keys, command keys, categories, and common strings.

- `format_temperature_high_low()` now accepts an optional `translator` parameter.
  When provided, the `H`/`L` temperature labels and compass wind directions are
  locale-aware (`H`/`L` → `В`/`Н` in Russian; `WNW` → `ЗСЗ`). Passed from
  `WeatherService`, `wx`, and `gwx` callers.

- `modules/alert_format.py` holds one NWS alert formatter, shared by `wx alerts`
  and the proactive `WeatherService` broadcasts. Both now localize from the same
  code path, so a Russian bot no longer answers `wx alerts` in English while its
  proactive alerts are Russian. It replaces four copies of the event-type
  abbreviation table and two of the time compactor, which had already drifted
  apart. Alert strings moved to `common.alerts.*` and wind directions to
  `common.wind_directions.*`, since a command and a service both read them.

- `BaseCommand.response_translator` exposes the per-message translator that
  `respond_in_sender_language` binds. Command helpers that format part of a reply
  need it so one line does not come back in the sender's language and the next in
  the bot's default; `wx_international` was reaching for the private
  `_response_translator` ContextVar to do this.

- Shlink is now supported as a URL shortener alongside v.gd / is.gd, selected with
  `short_url_website_service = shlink` under `[External_Data]`. It authenticates with
  `short_url_website_api_key` in an `X-Api-Key` header and needs `short_url_website`
  set to your own instance—there is no default, and the bot skips shortening rather
  than sending the key to a host you did not configure.

- `shorten` and `if_nonempty` response-template filters. `shorten` runs a value
  through the configured shortener and falls back to the original URL when shortening
  fails, so a clause is never lost to a network error. `if_nonempty:L` replaces a
  non-empty value with literal `L` and clears otherwise, which is how a whole clause
  is hidden rather than labelled: `{packet_hash|if_nonempty:"https://…/{packet_hash}"|shorten}`
  prints nothing at all when RF correlation fails, instead of a broken link. Both
  filters also answer to their other spellings—`shorten_url` in a template,
  `shorten_url` in a feed format, `if_notempty`—so a chain copied between a feed
  format and a command `response_format` works unchanged either way.

- Response-template filter arguments may be double-quoted, and a quoted argument may
  contain nested `{field}` placeholders: `{d|prefix_if_nonempty:"Dist {sender}: "}`.
  The quote ends the argument, so further filters can follow it. An unquoted
  `prefix_if_nonempty` argument still consumes the rest of the placeholder, which is
  what lets its literal contain `|`, so that form must stay last in its chain.

- `mqttN_keepalive` (default 60) sets the MQTT PINGREQ interval per broker. It was
  hardcoded at 60 before, which is long for websockets through a proxy that drops
  idle connections.

- `hops_min:N` response-template filter, alongside `pathbytes_min:N`. It clears a
  field unless the message actually travelled at least N hops, so
  `{firstlast_distance|hops_min:1|prefix_if_nonempty: | F/L Dist: }` drops the whole
  clause on a direct message. The distance placeholders render `N/A` when there is no
  path, and `prefix_if_nonempty` treats that as a value and prints its label, so a
  gate was needed; `pathbytes_min` was the only one available and it asks how the path
  is *encoded*, which meant throwing away a measurable one-byte multi-hop distance to
  suppress the direct case. `hops_min` asks about the route instead. An unknown hop
  count clears the field rather than guessing.

- `{packet_hash}` placeholder for `[Keywords]` responses, the test command's
  `response_format` and the path command's `reply_prefix`: the 16-char MeshCore
  packet identity hash (uppercase hex) of the packet that carried the request, so a
  reply can be tied back to a specific transmission when comparing paths. It comes
  only from the routing info of an RF packet actually correlated to the message, and
  renders empty otherwise, so a hash from an unrelated transmission is never shown.

- **Scheduled messages can be managed from the web viewer** (#174). A new Schedule page
  lists every `[Scheduled_Messages]` entry with its next run time and offers add, edit
  and delete. Changes are written to `config.ini` and applied by a queued config reload,
  so no restart is needed. The schedule builder composes the cron key from plain-language
  options and previews the next five runs; entries the bot cannot run are shown as
  **Not scheduled** with the reason rather than hidden. It edits the same config section
  the bot already uses, so there is no second source of truth.

- Documented installing with `pipx`, which sidesteps PEP 668 on Debian 12+, Ubuntu
  23.04+, Fedora and Arch (#222), including where `config.ini`, the database and
  `local/` live—everything resolves relative to the config file's directory, so an
  absolute `--config` is what makes a pipx install deterministic.

- Migration 23: nullable `snr` / `rssi` columns on `observed_paths` for
  zero-hop advert rows.

- `{cmd:<command> [args]}` placeholders in `[Scheduled_Messages]`: a scheduled message
  can embed the reply of any bot command, so a recurring forecast is
  `0 6,12,18 * * * = Public:{cmd:wx Seattle}` rather than a per-service schedule
  setting. The command runs for its text only and transmits nothing itself
  (`CommandManager.render_command_output`); unknown, disabled, admin-only, timing-out
  and silent commands expand to nothing rather than airing raw placeholder text.
  Bounded by the new `[Bot] scheduled_command_timeout_seconds` (default 30). Two
  non-configurable airtime guards apply: a schedule using `{cmd:...}` must not fire
  more often than every 15 minutes (rejected at startup, measured by the tightest gap
  so `0,1 * * * *` counts as 60 seconds), and the command's own `cooldown_seconds` is
  still enforced.

- `{path_distance}` is now available in the path command's `[Path_Command] reply_prefix`,
  reporting total distance travelled (sender → hops → bot, e.g. `12.4km`) and rendering
  empty when any node in the chain has no usable coordinates. The prefix now supports the
  same pipe filters as the test command's `response_format`, so
  `{path_distance|prefix_if_nonempty:📏 }` drops the label along with the value.

- `install-service.sh --install-extras` installs the optional profanity-filter and
  geocoding packages without prompting, for unattended installs and upgrades. It
  takes precedence over the in-place `--update-venv` path, so the two can be
  combined.

- `[PacketCapture] observer_name`—an optional name reported as the `origin` of
  MQTT packet and status payloads. It lets the observer/analyzer identity differ
  from the MeshCore RF node, which is useful when one bot name is already taken
  by the radio's advertised name. Unset (the default) keeps the previous
  behavior: the connected device name, falling back to `[Bot] bot_name`.

- `local_translation_path` in `[Localization]` points at your own translation
  catalog, merged over the distributed one key by key, so you can translate a
  local command or override a single shipped string without editing a file that
  an upgrade will replace. Defaults to the `translations/` directory inside
  `[Bot] local_dir_path`, resolved to an absolute path so it does not depend on
  the working directory.

### Changed

- `meshcore` now requires 2.3.14 or newer. Before 2.3.13, `send_msg_with_retry`
  reported ACKed DMs as failures: it subscribed to the ACK only after `send_msg`
  returned, so an ACK queued right behind `MSG_SENT` was dispatched with no
  listener, and each attempt accepted only its own ACK code, so a late ACK
  answering an earlier attempt was ignored (meshcore_py#108). The bot logged
  "no ACK received after retries" and skipped the delivery bookkeeping for
  messages the recipient had in fact received.

- `{elapsed}` in test/keyword replies renders as seconds once the delay is a
  second or more (`1.5s` instead of `1500ms`), so a typical ack stays shorter
  (#275). Sub-second times still print as milliseconds.

- Response templates are parsed by a character-by-character state machine rather
  than by splitting on delimiters. Placeholders can now nest (`{"Dist: {d|hops_min:1}"}`)
  and filter arguments can be quoted. Field values are substituted into the output
  and never re-scanned, so a sender-supplied phrase still cannot inject a placeholder.

- Web viewer navigation is grouped: Radio, Scheduled Messages, Greeter, Feeds, Plugins
  and Configuration now sit under a single **Settings** gear menu, leaving Dashboard,
  Real-time, Contacts, Mesh Graph and Logs on the bar. The current page is highlighted,
  including the gear when a settings page is open.

- Added notes on connecting to waev.app MQTT brokers to the `packet_capture.md` file.

- MQTT brokers on `waev.app` now default to a JWT lifetime they accept (#248).
  waev.app refuses a token whose `exp` is more than an hour past its `iat`, so the
  project-wide 24-hour default never authenticated there and the operator saw only a
  bare auth failure. Those hosts now get a 3600s TTL with renewal at 3500s unless a
  value was configured for them, per broker or globally, in which case the configured
  value still wins. The choice is logged. Only `waev.app` and its subdomains match; no
  other broker's defaults change.

- The `[Keywords]` newline instructions now say the escape is a *backslash* and that
  `/n` is two literal characters (#277), and they no longer use `test` as the example
  keyword. `test` and `t` are served by the built-in test command, not the plain
  keyword path, so the mesh-info placeholders listed in that same block render empty
  there. Both facts are now stated where the example lives, along with the
  configparser continuation form, which needs no escape at all.

- The packet-capture docs no longer show a naive local timestamp in the published
  packet and status examples (#276). The bot has published UTC with a `Z` suffix since
  v1.0.0; only the examples still read as local time.

- `outgoing_flood_scope_override = none` is now read as global flood on the
  send path, as it already was everywhere else. `send_channel_message` tested
  the raw value against a fixed tuple, so the lowercase spelling became the
  region `#none` and sent scoped.

- Striped and hovered table rows in the web viewer's dark mode no longer render
  Bootstrap's light-theme text color on a dark background (about 1.3:1
  contrast). The dark overrides set a background but not a color, so every
  `.table-striped` page was affected.

- `[Joke_Command] joke_enabled` and `[DadJoke_Command] dadjoke_enabled` are now
  listed in the shared legacy-alias table. Both commands accepted that spelling
  at runtime through their own fallback, but the settings UI read only the
  `[Jokes]` spelling, so a bot disabled the same-section way showed as enabled
  on the plugin settings page.

- A region-scoped channel message now restores global flood even when
  `set_flood_scope` raises. The restore only ran in the `finally` around the
  send, so a set that raised left the device pinned to that region and every
  later send—channel replies, DMs, scheduled sends—went out under it.

- A DM waiting for its ACK no longer holds the radio. Radio commands were
  serialized per call, so a DM's retry loop kept every other command waiting
  through all of its ACK timeouts (up to ~36 s with the default three attempts),
  stalling channel replies, other DMs, and scheduled sends. The lock now covers
  one frame and the radio's immediate reply, and ACK and remote-response waits
  run outside it, so neighbor scope requests no longer stall replies either. A
  region-scoped channel message now holds the radio from setting its flood scope
  through restoring it, so no other send goes out under that scope.

- A radio connection is no longer accepted when every channel read times out or
  returns no usable channel data (#266). Startup and reconnect now retry the
  channel scan three times, keep an empty result out of the valid cache and
  database, then fail the connection cleanly so the normal restart/reconnect
  path can try again instead of running a bot that cannot route replies.

- Daily Weather Service forecasts now retry transient Open-Meteo failures at
  5, 15, and 30 minutes after the original run (#264). HTTP 429, 500, 502, 503,
  and 504 responses plus transport failures use one replaceable retry job,
  while permanent HTTP errors stop immediately and a successful retry sends
  the forecast only once.

- `help <command> <subcommand>` now resolves help for the base command while
  preserving the full message for context-aware help text (#285). Exact
  multi-word aliases such as `dad joke` and `ps aux` still take precedence
  over the base-command fallback.

- Service installers no longer leave `venv/bin/pip` and other console scripts
  pointing at the temporary build environment after an atomic virtualenv swap.
  `--update-venv` also repairs already-broken shebangs before replacing the old
  environment (#229).

- Direct messages from newly advertised companions resolve through
  `pending_contacts` until the next contact snapshot, so a successful command ACK
  is no longer followed by a failed keyword reply.

- Command matching preserves the original on-air message body while using a
  cleaned copy for mention and trigger matching. Commands and web-viewer events no
  longer receive content altered as a side effect of dispatch (#267).

- The dark mesh map uses OpenFreeMap instead of Carto's retired unauthenticated
  raster tiles. Browsers without the required WebGL support fall back to an
  inverted OpenStreetMap layer instead of displaying a blank map.

- ARMv7 service and Debian-package installs use the piwheels index and the shipped
  compatibility constraints consistently, avoiding source builds and incompatible
  dependency selections on 32-bit Raspberry Pi systems (#269).

- Published packet payloads carry UTC in every time field, not just `timestamp`
  (#278). `time` and `date` came from a local `datetime.now()` while the
  `timestamp` beside them was UTC, so a consumer reading the pair off a bot in a
  non-UTC zone saw a skew of exactly that zone's offset and flagged the observer's
  clock as wrong. The original script took those two fields off the firmware log
  line, which runs on the device's UTC clock, so a host-local reading was never
  intended. All three fields now render one UTC instant.

- Weather output no longer leaks translation key paths into mesh broadcasts. The
  localization pass replaced several `dict.get(key, fallback)` lookups with bare
  `translate()` calls, and `Translator.translate` returns the dotted key path when
  a key is missing from both the locale and the English fallback—deliberate, so
  missing translations are visible in development, but it reaches the air in
  production. An NWS title we cannot classify (`event_type = "Unknown"`, e.g.
  "Hazardous Weather Outlook") rendered as
  `⚪Hazardous services.weather_service.event_types.Unknown`; an unmapped WMO code
  rendered as `services.weather_service.weather_descriptions.4`; and a
  `wind_speed_unit` with unexpected casing rendered as
  `services.weather_service.wind_speed_units.KMH`. `alert_format.translate_or()`
  now carries an English default for each, and `WeatherService` normalizes and
  validates its three `[Weather]` unit settings the way `GlobalWxCommand` already
  did.

- Alert expiry times render correctly in every locale. `_format_alert_compact`
  formatted a timestamp to a string and then re-parsed it with `(\d+)(AM|PM)` and a
  hardcoded English month list, so any locale with translated months took the wrong
  branch and then failed the regex, truncating mid-string:
  `🟠Flood Warning King до июн 28 6 дн от NWS SEA`. Adding a space before AM/PM —
  needed because Russian writes "6 дня", not "6дня"—broke the same regex for
  English too, spending 8 characters of a 130-byte budget on a redundant date and
  pushing the shortened URL out. Times are now carried as parsed parts and rendered
  through a per-locale `common.alerts.time_12h` template, so nothing re-parses
  localized output.

- Month names are abbreviated again, and no longer corrupted. The rewritten
  `_compact_time` iterated over month *abbreviations* and replaced them in the
  string rather than mapping full names to abbreviations, so English stopped
  shortening ("June 28" stayed long) and Russian replaced the "Jun" inside "June",
  leaving a stray Latin "e": `июнe 28`. The full-name mapping is restored, reusing
  the existing `common.date_time.month_abbreviations` instead of the duplicate
  `services.weather_service.months` block the pass had added.

- `gwx` display units follow the `[Weather]` unit config instead of the response
  language. Visibility and pressure were switched on `base_language != 'en'`, so a
  bot with `language = ru` and the default `temperature_unit = fahrenheit` printed
  Fahrenheit temperatures beside kilometers, and `en-GB` was forced to miles. Which
  pressure unit reads as normal is a locale convention rather than a
  metric/imperial split, so each catalog now names its own via
  `commands.gwx.pressure_unit` (`mmhg` for `ru`, `hpa` elsewhere)—previously
  every non-English locale inherited mmHg from the English catalog, whose
  `pressure_mmhg` string contained Russian text ("мм рт. ст."), giving German and
  French users Cyrillic pressure units. The Russian `visibility` string, which the
  imperial branch uses, said "км" and now says "миль".

- Localized `H`/`L` temperature labels reach a standard install. `config.ini.example`
  shipped `temperature_high_low_format` and its two siblings uncommented with
  literal `H:`/`L:`, and a config value always beats the new locale-aware default —
  so a Russian bot built from the documented example still rendered `H:47°C L:33°C`.
  The example now uses the `{high_label}`/`{low_label}` placeholders, which were
  documented in the function docstring but not in the file, and hardcoding `H:`/`L:`
  remains available for operators who want English labels regardless of language.

- `gwx` high/low labels follow the reply's language. `_format_high_low` passed
  `bot.translator` rather than the per-message translator, so with
  `auto_detect_language` on, an English-default bot answering a Russian sender
  localized the rest of the line but not `H:`/`L:`. The same call in `wx_command`
  is fixed alongside it.

- `gwx` no longer overruns the RF byte limit on multi-byte locales. The check
  guarding the extra conditions block compared a character count against a budget
  derived from bytes, while the rest of the function used `_count_display_width`
  (UTF-8 bytes). Cyrillic is two bytes per character, so the check saw roughly half
  the real size and appended the block after the budget was already spent.

- `wx hourly` no longer answers `commands.wx.hourly_not_available` when NOAA
  returns no hourly periods. The key was never in any catalog, so the raw key
  path reached the user; predates this branch, found while auditing every
  translation key the weather modules reference.

- Restored nine `commands.gwx` English strings that the localization pass reworded
  for no functional reason, including the configuration hint in
  `mqtt_weather_no_subscriber`—"MQTT weather subscriber is not active (enable
  [MqttWeather] and custom.mqtt_weather.* topics)" had become "MQTT weather
  subscriber not active", dropping the only pointer to the two keys a
  mis-configured operator needs. The rewordings had also diverged from the
  identical `commands.wx.*` strings and from the nine other catalogs still carrying
  the old English as their fallback text.

- `path` no longer answers "No path information available in current message" on a
  busy mesh (#255). Verifying a channel message against the RF cache only ever
  checked the newest row, which assumes the RF log row and the decoded CHAN event
  for one reception arrive back to back with nothing in between. On a dense mesh
  they do not: a repeater's echo of the very same packet is routinely logged in the
  gap. The reporter's message was heard directly (`SNR 13.25`, 0 hops) and again via
  repeater `f0` 185 ms later (`SNR 12.0`, 1 hop); both rows carry packet hash
  `392926C85DCB87D0`, but the check saw only the echo, disagreed on path length and
  SNR, and left the route unresolved—so the bot withheld a path it had decoded
  correctly. The cache is now searched for the row the payload matches instead of
  testing just the most recent one. Rows that agree must resolve to a single packet
  hash, so two unrelated packets that happen to agree stay a fallback and #80's
  guarantee is unchanged: a route is still only ever attributed on evidence. SNR and
  RSSI now come from the message's own reception too, rather than from whichever
  packet was heard last.

- MQTT brokers no longer flap in a reconnect storm (#248). Three things stacked up.
  First, the packet-capture watchdog ran `client.reconnect()` from its own thread
  every 30 seconds whenever `is_connected()` was false—which includes every moment
  paho's network thread is inside its own backoff. Two threads driving one client's
  socket produced duplicate CONNACKs, spurious `MQTT_ERR_PROTOCOL` disconnects, and a
  fixed-interval retry that flattened paho's 1→120s backoff into a hot loop. The
  watchdog now observes, refreshes an expiring auth token so paho's next attempt can
  succeed, and only intervenes when the network thread is gone and nothing is
  retrying at all. Second, the generated client ID had no per-broker component, so
  every broker in the process connected under the same ID; two hostnames belonging to
  one cluster (`mqtt-a` and `mqtt-b` of the same service) evicted each other's session
  on a six-second cycle. IDs are now distinct per broker. Third, a disconnect logged a
  bare `rc=`, which reads against the CONNACK table even though paho reports
  `MQTT_ERR_*` there—`rc=2` is a protocol error, not "client identifier rejected" —
  so it now names the code.

- A renewed MQTT auth token is now actually put in force. MQTT presents credentials
  once, at CONNECT, so `username_pw_set` on a live session changed nothing and the
  connection kept running on the token it was opened with until the broker evicted it
  at that token's `exp`. Renewal is now followed by a clean, serialized reconnect
  (`disconnect` → `loop_stop` → `reconnect` → `loop_start`, in that order, so the
  network thread is joined before anything else touches the socket). Set
  `mqttN_jwt_reconnect_on_renew = false` for a broker that ignores expiry on live
  sessions.

- Startup config-lint findings now go to the log file. They were printed to stderr
  before the bot (and therefore its logger) existed, so under systemd they reached
  only the journal and never `logs/meshcore_bot.log`. The linter had correctly
  reported `[Test_Command] unknown key 'alias'. Did you mean 'aliases'?` on three
  consecutive startups without that ever being visible to the operator reading logs.
  Findings are still collected before anything opens the database, and stderr remains
  the fallback when bot construction fails, which is when a config problem is the
  likeliest cause.

- `{hops}` and `{hops_label}` in a `[Keywords]` response now report the same hop count
  a command response would for the same packet. The keyword formatter carried its own
  implementation that consulted only `message.hops` and the path display string, so it
  answered `?` whenever the count was known only from `routing_info`, and preferred a
  stale path string over the packet's own `path_length` when both were present. All
  three formatters now share `utils.message_hop_count`.

- `pathbytes_min` no longer treats a direct message as a multi-byte path, so
  `{path_distance|pathbytes_min:2|prefix_if_nonempty: | Path Dist: }` stops printing
  `| Path Dist: N/A` on a hopless packet. `bytes_per_hop` describes how a path is
  encoded, and a direct packet has no path for it to describe, so
  `bytes_per_hop_from_routing_and_nodes` now returns 1 whenever the packet reports no
  hops—which is what its docstring already claimed. The bug was latent until channel
  messages started carrying routing info.

- Channel messages are now tied to their own RF packet, so `{packet_hash}`, `{path}`
  and `{connection_info}` resolve on a channel instead of coming back empty or
  `Unknown`. MeshCore's CHAN event carries neither `raw_hex` nor a pubkey prefix, so
  none of the prefix strategies in `find_recent_rf_data` can fire and every channel
  message fell through to the most-recent-packet fallback, which #80 correctly
  refuses to attribute a route from. The decoded payload does restate three things
  the RF row records independently—payload type, path length and SNR—so the fallback
  can now be checked instead of assumed. SNR is the discriminating field: it is one
  reception's measured value, quantised to 0.25 dB. Across 55 channel messages in my
  logs the immediately preceding RF row agreed on all three every time, and a row
  that disagrees, or that is older than the correlation window, stays a fallback.
  Side effect worth knowing: verified channel messages now contribute their path to
  the mesh graph, which they never did before.

- `flood_scopes = *` no longer drops every channel message. Requiring RF data
  correlated to the message before `*` could authorize a reply looked reasonable,
  but MeshCore's CHAN payload carries neither `raw_hex` nor a pubkey prefix, so a
  channel message has no correlation key at all and always lands on the
  most-recent-packet fallback. The gate could therefore never pass: across three
  log files every one of 45 received channel messages was rejected. `*` now also
  accepts the window-wide absence of scope-eligible traffic as proof: a scoped
  message travels as TRANSPORT_FLOOD GRP_TXT, so if the radio heard no such packet
  while the message arrived, the message cannot have been scoped. Unlike a route
  type read off a fallback row, that doesn't depend on having picked the right
  cached packet, so genuinely ambiguous cases—a TC_FLOOD GRP_TXT heard alongside
  the message—still fail closed.

- The web viewer's radio **Disconnect** button is now **Stop Bot** and asks for
  confirmation first (#240). It never was a radio-only disconnect: the main loop runs
  while the bot is connected, so disconnecting ended the process, which surprised at
  least one operator running under `tmux` with nothing to restart it. The confirmation
  spells out that the bot stops completely and only returns if systemd or Docker
  restarts it.

- Corrected the `[External_Data] repeater_prefix_api_url` comment, which claimed that
  leaving it empty "disables prefix command functionality" (#70). Empty is the normal
  setup: the prefix command answers from the bot's own database. The option only adds
  an optional external dataset, and its JSON contract is now documented.

- `message_stats.path` no longer reports another packet's route (#80). When RF
  correlation failed, `find_recent_rf_data` fell back to the most recent packet in the
  cache, and the caller attributed that packet's route to the message—which is how a
  multi-hop message was occasionally recorded as a single direct hop. Correlation
  results are now tagged with how they were matched, and an uncorrelated fallback is no
  longer allowed to supply a route for either channel messages or DMs. The route is
  left unresolved instead of being fabricated. This also stopped a wrong edge being
  written to the mesh graph, and stopped the `path` command receiving another packet's
  `routing_info`. SNR and RSSI still use the fallback as before.

- Dashboard **One-hop neighbours** now lists radios this node heard directly
  (MeshCore hop count 0: empty RF path), not originators of 1-hop relayed
  adverts. Empty-path adverts are stored in `observed_paths` with SNR/RSSI;
  neighbor-discover cycles refresh SNR on those rows. A one-time backfill
  copies recent zero-hop ADVERTs out of `packet_stream`.

- **Airplanes / ADS-B** no longer depends on the public airplanes.live API,
  which now returns HTTP 403 for unregistered clients (#244). Default
  endpoint is `https://api.adsb.lol/v2/`; existing `api_url` values pointing
  at `api.airplanes.live` are remapped automatically. Local readsb URLs are
  unchanged.

- `cmd` no longer lists commands that are disabled in `config.ini`. Commands
  with no `[<Name>_Command]` section at all are still listed, as before.

- Stale-contact cleanup no longer retries forever (#176). When the device refuses to
  remove a contact the contact stays in the list, so every sweep re-selected it and
  logged the same failure again—hundreds of `Failed to remove stale contact` warnings
  that only a restart cleared. A contact is now dropped from cleanup after
  3 consecutive refusals, with one summary warning explaining that the list may stay
  near its limit. A successful removal clears the count.

- Contacts whose device clock was never set are no longer treated as stale. MeshCore
  seeds an unset clock with a hardcoded time—`1715770351` (15 May 2024) or
  `1772323200` (1 Mar 2026)—so a never-synced node advertises that seed rather than
  a real observation. The bot read it as extreme staleness, which put unsynced but
  perfectly active contacts at the top of the removal list, consuming the whole
  per-sweep budget and repeatedly trying to evict live nodes. This is what the
  `722 days ago` entries in #176 were: the 15 May 2024 seed, not contacts last heard
  in 2024. A raw `0` (decoding to 1970) is covered too, and genuine adverts near a
  seed are unaffected.

- The same unset-clock check now guards every purge path, not just stale-contact
  cleanup. `_get_repeaters_for_purging`, `_get_companions_for_purging` and
  `purge_old_repeaters` all ranked an unset clock as maximum age, so an active node
  that had never been time-synced was the *first* candidate for eviction. Unknown
  staleness is no longer grounds for removal.

- Command execution failures log a full traceback instead of a bare exception
  message, so the failing file and line are visible without reproducing the error.
  The reply sent over the mesh is unchanged—it still carries only the exception
  text, with no filesystem path and no extra airtime.

## [1.0.0] — 2026-08-07

v1.0.0 marks the first stable release. It adds zero-hop neighbor discovery, a
rebuilt snapshot-backed web-viewer dashboard, transport recovery, location and rain
improvements, World Cup support, safer feed and outbound HTTP handling,
command-prefix enhancements, and substantial web-viewer performance and security
work.

The configuration format, command syntax, service layout, and web-viewer API are now
considered stable; breaking changes to them will come with a major version bump.

### Added

- Zero-hop neighbor discovery in the packet capture service, ported from
  `meshcore-packet-capture` (itself a port of the observer firmware's neighbors
  feature). On a long interval (12–336 h, default 24) the bot asks which
  repeaters it hears **directly** and records each confirmed link with its
  measured SNR. `[PacketCapture] neighbors_enabled` is the single switch and is
  off by default; every enabled broker publishes the snapshot once it is on
  (`mqttN_neighbors` defaults true, so set it false to hold a broker back). The
  neighbors topic is derived from each broker's packets topic by swapping the
  last segment, so a templated broker gets
  `meshcore/{IATA}/{PUBLIC_KEY}/neighbors` — the topic the firmware uses. A
  derived location-routed topic is skipped with a warning when no `iata` is set,
  rather than publishing into `meshcore/XYZ/...`. Snapshots are non-retained,
  because `heard_secs_ago` is relative to publish time.
- Confirmed direct links are now the strongest evidence class in the database:
  two full 32-byte public keys plus a first-party RF measurement, where path
  inference has only 1–3 byte prefixes and no keys. Stored in `neighbor_links`
  (adjacency, migration 22) and `neighbor_observations` (per-cycle history,
  pruned by `neighbor_observations_retention_days`, default 365).
- Mesh graph integration: a **Neighbors Only** evidence mode on the mesh page
  and `GET /api/mesh/edges?evidence=neighbors`, deriving edges purely from
  `neighbor_links`. Unlike the multi-byte mode these edges carry populated public
  keys and real SNR, and they render as heavier lines. Confirmed neighbors are
  also labelled as such in the combined view, and count as provenance-trusted
  when framing the initial map. `neighbors_feed_mesh_graph` (default on) also
  writes them to `mesh_connections`.
- `neighbors` DM command to run one cycle on demand — the scheduled interval has
  a 12 h floor, which makes testing impractical otherwise. Acknowledges
  immediately and reports in a second DM once the listen window closes. Worth
  adding to `[Admin_ACL] admin_commands`, since a cycle spends airtime.
- Optional region-scope collection (`neighbors_collect_scopes`), **off by
  default**: each request holds the bot's single radio command lock for up to
  ~25 s, and for a repeater with no stored path the meshcore library reaches
  zero-hop by temporarily rewriting that contact's path on the device. The
  default cycle costs one radio command plus a passive listen window, during
  which the bot stays fully responsive.
- Automatic serial, BLE, and TCP transport reconnect handling, including service
  plugin re-subscription after reconnect.
- Minute-level rain and precipitation nowcasts with optional proactive notifications.
- World Cup command and live event announcement service.
- Opt-in sender-language detection for localized greeting replies, with
  keyword-first detection and an optional `langdetect` extra for longer text.
- Centralized location resolution and geocoding helpers shared by weather, AQI,
  path, and related commands.
- Web-viewer plugin settings, node settings, multi-byte evidence views, and
  paginated contacts APIs.
- Database restore tooling and hardened service-layout migration for configuration,
  state, logs, and local plugins.
- Flexible command prefixes: single, multiple, or decorative prefixes, with
  permissive and strict matching modes and optional bare commands.
- Per-channel flood scope configuration for more granular message routing.
- Optional packet-capture payload decoding — `GRP_TXT` channel messages are
  decrypted and `ADVERT`s parsed into a nested `decoded` object. Publishing it to
  MQTT is off by default and set per broker via `mqttN_include_decoded`.
  Packet-log rotation (off/size/time) is configurable.
- `{hops}` and `{hops_label}` placeholders for path command replies, and an RSSI
  placeholder for test command responses.
- Configuration is validated on every startup, surfacing misspelled sections and
  keys that previously failed silently. `validate_config.py --strict` checks a
  config before upgrading.
- DARC MOWAS alerts map German region IDs (*Regionalschlüssel*) to MeshCore scopes,
  limiting each alert to the regions it was issued for.
- NWS gridpoint data as the US precipitation-nowcast source.
- A tracked `LICENSE` file (MIT) and matching `pyproject.toml` license metadata, so
  built wheels and packages carry the license the README has always declared.

### Changed

- `meshcore` minimum raised from 2.3.6 to 2.3.8. Required for
  `send_node_discover_req` / `req_regions_sync`, and for the bounded, serialized
  BLE write.
- Rebuilt web-viewer dashboard, served from a background snapshot instead of
  recomputing statistics on every request. A refresher thread in the viewer
  process writes `daily_rollup` (one row per local date) and
  `dashboard_snapshot` (a single JSON row), so a page load reads one row rather
  than running ~50 aggregate queries five times over.
- Daily trends that outlive retention: `message_stats` and friends are pruned at
  7 days and `packet_stream` at 3, so a 30-day chart had nothing to draw from
  until now. Signal metrics are stored as sums and counts, never means, so any
  window re-aggregates correctly.
- New `/api/dashboard/{summary,series,top,windows,refresh}` endpoints. `summary`
  sends a strong `ETag`, so the page's 30-second poll is normally a bodyless
  `304`, and polling stops entirely while the tab is hidden.
- New dashboard tiles and charts: routing mix (flood vs direct), hop-count and
  path-length histograms, a 30-day multibyte adoption trend, busiest repeaters,
  and a role mix.
- One-hop neighbors panel, with a 24-hour / 7-day selector: the nodes whose
  advert reached this radio in a single hop, weakest measured link first.
  Membership is derived from observed path evidence rather than from
  `complete_contact_tracking.hop_count`, which is not trustworthy — it claims
  800 zero-hop contacts on the live database while only 68 have any one-hop
  path to corroborate it, their stored SNR piles up in a 1.5 dB band (655 of
  800 between 11.25 and 12.75 dB), and their RSSI clusters near -45 dBm. That
  is the signature of one strong local link being recorded against every node
  whose traffic arrived through it, not of hundreds of separate radios. SNR is
  therefore shown only where the path evidence and the stored hop count agree;
  the rest read "no signal reading" rather than borrowing another link's
  measurement.
- Payload-type mix beside the routing mix, over the same packets — what the
  traffic is, next to how it is routed. Category lists roll their tail into
  "Other" rather than truncating, so the bars still sum to the total printed
  beside them.
- Hop-distance chart carrying two distributions: nodes by their closest advert
  path, and arriving flood packets by how far they had already travelled. One
  counts nodes and the other packets, so both are drawn as a share of their own
  total with raw counts in the tooltip. On the live mesh nodes peak at 2-3 hops
  and fall away quickly while flood traffic peaks at 5 with a much longer tail —
  a nearby neighborhood absorbing flood from well beyond it.

  Note that the two source tables measure paths in **different units**:
  `observed_paths.path_length` is a byte count, so hops are
  `path_length / bytes_per_hop` (a 3-hop multibyte path is 6 or 9), while
  `packet_stream.path_len` is already a hop count with its byte length kept
  separately as `path_byte_length`. Applying either rule to the other table
  silently rescales an axis; both are pinned by tests. This replaces the
  earlier raw path-length chart, which read bytes as hops, and the chart built
  on the untrustworthy stored hop count.

  Hop buckets holding under 0.1% of the flood series are not drawn — the tail
  decays for around twenty hops in bars under a pixel tall — and the amount
  withheld is stated beneath the chart (1,467 packets, 0.9%, on the live mesh,
  taking the axis from 64 buckets to 44). Percentages remain shares of the full
  series rather than of the drawn subset, so hiding the tail cannot inflate the
  bars that remain. The node series is never thresholded.

  The chart still computes the full protocol range: a 64-byte path is 64 hops
  at one byte per hop. The old dashboard's `BETWEEN 0 AND 32` filters, carried forward
  at first, discarded 5,654 flood packets arriving from as far as 63 hops, and
  because that limit applies after the per-node minimum it would erase a node
  whose closest path was longer than 32 hops rather than plotting it at the far
  end.
- New `[Web_Viewer]` settings: `dashboard_snapshot_enabled`,
  `dashboard_snapshot_interval_seconds`, `dashboard_snapshot_history_days`, and
  `dashboard_packet_backfill_rows`.
- Partial index `idx_packet_stream_undimensioned` as the backfill worklist.
  Probing for remaining un-dimensioned rows was otherwise a full table scan,
  and it cost the same 4.6 seconds *after* the backfill finished as during it,
  because finding nothing still meant reading everything.
- Time-window selectors are now built from each source's configured retention.
  The dashboard previously offered "30d" and "All" against tables pruned at 7
  days, so three of the four choices returned the same number under a label
  that claimed otherwise.
- The incoming-packet chart no longer claims to show 7 days. `packet_stream` is
  pruned at 3 days, so the covered window is now measured and labelled from the
  data — and shown beside a genuinely 7-day contacts chart it can be compared
  to.
- `packet_stream` gained denormalized `route_type_name`, `payload_type_name`,
  `path_len`, and `bytes_per_hop` columns, written at capture time. Aggregating
  these via `json_extract` cost 3–6 seconds per query on a large database.
  Existing rows are converted a bounded batch per refresh rather than in one
  table-rewriting migration.
- Dashboard JavaScript and CSS moved to static files, removing the CSP nonce
  requirement for the bulk of the page's code.
- `cleanup_old_stats` now also deletes rows dated implausibly far in the future.
  Such rows are never older than the retention cutoff, so they were immortal —
  observed in the wild dated 2103.
- Multi-byte mesh graph path splitting and aggregation now run in SQLite
  instead of materializing every retained path in Python. Time windows are
  applied after lifetime edge coalescing to preserve existing graph identity
  and count semantics. Graph startup also skips an unnecessary sort, and a
  table-specific `mesh_connections(last_seen)` index supports window and
  retention queries.
- Graph persistence defaults to batched writes for new installations. A flush
  uses one upsert batch and transaction instead of probing every edge before
  writing it, reducing WAL churn and SD-card writes while preserving immediate
  and hybrid strategies as explicit options.
- Feed polling now has bounded response and item limits, duplicate queue protection,
  per-feed serialization, and configurable post limits.
- Direct-message responses are split at MeshCore byte limits without breaking UTF-8.
- Mesh graph and contacts queries scope enrichment work to the requested page or
  visible data.
- Service installs keep executable code root-owned while configuration and runtime
  state remain writable only by the service account.
- The help command now respects its own `channels` override, falling back to the
  global `monitor_channels` only when no help command is loaded.
- The webhook service starts before the radio connection and returns HTTP 503
  until the bot is connected, narrowing the window for connection refusals.
- Weather alerts recognize NWS responses that mean "no coverage here" and stop
  reporting them as errors.

### Deprecated

- `GET /api/stats`. Every key name is preserved and the response now carries
  `Deprecation` and `Sunset` headers; use `/api/dashboard/*` instead. It will be
  removed at the next major version.

### Removed

- The orphaned `/stats` page, which was unreachable from the navigation and
  rendered stub charts that never populated.
- The dashboard's Live Activity feed. It opened three SocketIO subscriptions
  and re-rendered on every packet to duplicate a page that already exists at
  `/realtime`, so the dashboard now costs one snapshot read per poll and
  nothing else.

### Fixed

- Data retention now runs shortly after startup and then daily. It no longer
  requires 24 hours of uninterrupted uptime before the first cleanup, and its
  timer remains independent from the nightly maintenance email.
- Retention deletes now commit in configurable chunks and yield between
  batches, preventing a large first cleanup from monopolizing SQLite's writer
  lock on SD-card installations.
- Linux service installers now use 1GB memory and 200% CPU ceilings, providing
  Raspberry Pi graph and web-viewer workloads with practical headroom.
- The systemd restart limit now takes effect. `StartLimitInterval`/
  `StartLimitBurst` were set under `[Service]`, where systemd 230 and later
  ignore them, so the unit silently fell back to the system defaults of 5 starts
  in 10 s. Paired with `RestartSec=10`, which spaces attempts further apart than
  that window, the limiter could never trip and a bot that could not reach its
  radio restarted every 10 seconds indefinitely. Moved to `[Unit]` as
  `StartLimitIntervalSec=60` / `StartLimitBurst=3`, so a persistent failure now
  stops in `failed` state after three attempts. Fixed in both the shipped
  `meshcore-bot.service` and the unit generated by `scripts/build-deb.sh`.
- The mesh map now coalesces live edge events, serializes graph reloads, pauses
  hidden-tab refreshes, and caches concurrent multi-byte aggregation requests,
  preventing an open graph page from creating a CPU and SQLite I/O request
  storm on busy meshes.
- The web-viewer rotating-file handler now honors `[Logging] log_level`, while
  its journal handler retains an INFO floor to avoid duplicate debug writes.
- Closed outbound HTTP SSRF bypasses, including IPv4-mapped IPv6 and redirect/DNS
  rebinding cases.
- Hardened configuration reload rollback, scheduler operation claims, feed queue
  deduplication, and blocking weather-provider calls.
- Escaped user-controlled web-viewer content and neutralized Discord mentions.
- Restored Python 3.10 compatibility and expanded CI coverage through Python 3.13.
- `NEW_CONTACT` adverts are classified as known or new instead of always being
  logged as newly discovered.
- The standalone installer preserves custom alternative commands and symlinks, and
  rolls back a partial executable sync rather than restarting a half-updated tree.
- Startup validation now actually reports unknown and misspelled keys — including
  in `*_Command` sections — with a "did you mean" suggestion, instead of only
  checking section names and a hardcoded `[Connection]` pair.
- `!aqi`, `!rain`, `!snow`, `!aurora`, `!prefix`, `!alert`, and `!gwx` no longer
  block the event loop while geocoding; location resolution runs off-thread like
  the forecast fetch already did. `!prefix` was the worst case, reverse-geocoding
  once per matching repeater with the loop stalled throughout.
- The Nominatim rate limiter reserves its slot before the request instead of
  recording it afterwards, so concurrent geocodes can no longer clear the gate
  together and breach the 1 req/s policy. The geocode caches are locked against
  concurrent eviction.
- The web viewer footer and the `!version` command agree on dev and detached-tag
  checkouts; a detached checkout on a release tag reports that tag rather than
  `HEAD-<sha>`.
- `[Feed_Manager]` numeric limits are clamped to sane minimums. `max_items_per_check`
  below 1 no longer takes Python's negative-slice meaning; `max_posts_per_check` is
  enforced before an item is sent rather than after, while configured values below
  1 are clamped to 1; `feed_request_timeout` below 1 no longer disables the HTTP
  timeout outright; and `max_message_length` below 4 no longer lengthens the message
  it is meant to cap.

### Notes for downgrades

All schema changes are additive — two new tables, four new nullable columns, and
new indexes — so the data itself is safe to read with older code. However,
`MigrationRunner` fails startup on encountering an applied migration version it
does not know about, so downgrading below this release requires deleting the
corresponding `schema_version` rows.

### Contributors

Thanks to [@rlwilliamson-dev](https://github.com/rlwilliamson-dev) for the rain
nowcast work and the NWS gridpoint source, and to
[@fmoessbauer](https://github.com/fmoessbauer) for the MOWAS region-scope mapping
and code-style fixes.

## [0.9.3] — 2026-05-30

### Changed

- Bridged Discord messages set `allowed_mentions` to an empty list, so `@everyone`,
  `@here`, and role mentions arrive as plain text instead of pinging the channel.

### Documentation

- Expanded the command reference for `cmd`, `version`, `weather`, and `path` with
  usage examples and configuration options, and documented the `RandomLine`
  configurable triggers.
- Marked the global `[Aliases]` section deprecated in favor of per-command
  `aliases =` keys, and clarified the `[Rate_Limits]` and `[Webhook]` sections.
- Emphasized web-viewer security practices in the viewer documentation.

## [0.9.2] — 2026-05-17

### Fixed

- Webhook channel lookup strips a leading `#`, so posts match hashtag channels
  cached from the radio.
- The webhook endpoint returns HTTP 500 when the mesh send fails, instead of
  reporting success.

### Changed

- Packet capture applies log levels from its own verbose/debug settings rather
  than setting the global logger level, and logs a per-packet summary whose level
  follows those flags.
- Clarified how `outgoing_flood_scope_override` and `flood_scopes` interact, with
  more informative scope-resolution logging and RF-correlation eligibility checks.
- Corrected the documentation URL in the systemd unit and the command User-Agent.

## [0.9.1] — 2026-05-16

The theme of this release is flood-scope control: which slice of the mesh a given
outgoing message is flooded to.

### Added

- Optional regional `TC_FLOOD` scope configuration across services (weather,
  earthquake, webhook). `CommandManager` resolves the scope from the incoming
  message, the owning config section, or an explicit parameter.
- Optional flood scope for scheduled channel messages via `channel:#scope:body`
  in `[Scheduled_Messages]`.
- Five-field cron expressions and preset aliases for `[Scheduled_Messages]`. The
  legacy `HHMM` form is still parsed and warns.
- `reply_prefix` and `minimum_path_bytes` settings for the path command.
- `[Test_Command] response_format` supports piped path filters (`pathbytes_min`,
  `prefix_if_nonempty`) and takes priority over `[Keywords]`.
- Global and per-broker MQTT JWT settings: `jwt_ttl_seconds` and
  `jwt_renewal_interval`.
- `send_channel_message` accepts an explicit timestamp, enabling bit-identical
  message replication and chronological display ordering.
- DARC MOWAS retransmits bit-identical messages when a repeater ack is missing,
  so an emergency alert is not lost to a dropped ack.

### Fixed

- Direct-message responses route by `sender_pubkey` rather than `sender_id`,
  preventing misrouting when several nodes share a display name.
- Keyword and `RandomLine` channel replies now carry their configured flood scope.
- Scheduled sends are staggered by a deterministic delay
  (`scheduled_message_max_stagger_seconds`, default 1.5) and skip the global user
  rate limit, so simultaneous jobs are no longer dropped. Per-channel and
  `bot_tx` limits still apply.
- Mesh graph pending-update flushing no longer deadlocks.
- The feed manager checks lock status before acquiring it to prevent coroutine
  pileup, and the scheduler processes messages without blocking its main thread.
- Advert flag parsing uses bitwise operations so invalid flag values degrade to a
  warning instead of failing to parse.
- DARC MOWAS message chunks get ascending timestamps, giving receivers correct
  ordering and deduplication.
- Service names strip leading and trailing underscores, so `<foo>_Service`
  resolves to `<foo>` rather than `<foo>_`.

### Contributors

Thanks to [@fmoessbauer](https://github.com/fmoessbauer) for the MOWAS
reliability work and the service-name fix (#182, #183).

## [0.9.0] — 2026-04-17

v0.9.0 is a large release that focuses on operational reliability, observability, and
deployment ergonomics. The headline additions are the authenticated real-time web
viewer, a full APScheduler rewrite, multi-arch Docker images, `.deb` packaging, a
migration-versioned aiosqlite DB, and numerous message-handling and radio-health
hardening fixes.

### Highlights

- **Real-time web viewer**: auth, contact management, live packet/message/log/mesh
  streaming, admin config editor, maintenance tools, DB backup UI, API Explorer tab,
  and early-start initializing banner.
- **Radio reliability**: zombie-radio detection with health probe and banner alerts,
  radio-offline fail state, send suppression during outages, `asyncio.wait_for`
  guards on `send_advert` / `disconnect_radio` / `reboot_radio`, radio debug mode
  toggle, packet-capture restart-storm prevention, auto-restart and reconnect logic.
- **Scheduler migration**: scheduler slimmed and switched to APScheduler; maintenance
  moved to its own module; signal-driven graceful shutdown and config reload; backup
  scheduler fire-window fix (BUG-024).
- **Database**: aiosqlite `AsyncDBManager`, versioned migrations in `db_manager`,
  safer ALTER-TABLE startup migrations for `channel_operations` and
  `feed_message_queue` (BUG-002), improved connection lifecycle across modules
  (BUG-017).
- **Packaging**: `.deb` build via `scripts/build-deb.sh`, multi-arch Docker images
  with SBOM + provenance, `check-package-data.sh` dist verification, ncurses config
  TUI (`scripts/config_tui.py`), bot admin HTTP server + `reload_config.sh`.
- **Rate limiting & safety**: per-channel rate limiting, per-user cooldown defaults
  tightened, thread-safe rate limiter with LRU SNR/RSSI caches, inbound webhook relay
  with bearer-token auth, SSRF hardening and log-injection sanitization, allow-local
  SMTP flag.
- **Commands**: `!schedule`, `!version`, `!path` geographic scoring toggle, airplanes
  (full list, no truncation), weather (high/low display, Open-Meteo model selection,
  MQTT weather, location fallback, multi-day forecasts), fortune (BSD format),
  RandomLine, configurable command reference URL.

### Added

- Authenticated web viewer with real-time streams (`packet_stream`, `command_stream`,
  `message_stream`, `log_stream`, `mesh_graph`) — see `93f73a1`, `a15827b`,
  `23f652f`, `4685ea7`, `da2e39c`, `ae52be4`, `9be5166`, `6246a81`.
- Web viewer admin config editor with password redaction and CSRF protection
  (`3a9f710`, `8bea10c`); live banner polling and early-start banner (`23f652f`).
- API Explorer tab and actionable error messages in the viewer (`a15827b`, `75be386`).
- Zombie-radio detection, health probe, timeout guards, and alert system (`d0ae737`,
  `8b14c40`); radio-offline fail state with send suppression and auto-restart
  (`51ab5d3`); radio debug logging mode with web UI toggle (`9ce6970`).
- APScheduler-based scheduler, maintenance module, graceful shutdown via Unix
  signals, and config-reload support (`aa2677b`, `07a2db4`, `904303f`).
- `.deb` packaging, multi-arch Docker build pipeline with SBOM + provenance, ncurses
  config TUI (`c7f2bdb`, `5b6f282`, `da1e68f`).
- Bot admin HTTP server + `reload_config.sh` CLI (`773b80f`).
- Inbound webhook relay with bearer-token authentication (`d07cca6`).
- Per-channel rate limiting (`25eb7cc`) and thread-safe rate limiter with LRU SNR
  and RSSI caches (`ea0e25d`).
- `!version` command and web-viewer footer version string (issue #91, `883b67d`,
  `fbf3995`).
- `!schedule` command listing scheduled messages and advert interval (`97e5c59`).
- `!path` geographic scoring toggle (`2a3a787`) and multibyte path chart rendering
  (`fbf3995`, `c6a7355`).
- Fortune command reading BSD fortune files (`13c10fd`) and RandomLine command
  (`a4d5f54`); `cmd_reference_url` option for `Cmd_Command` (`90fdd0c`).
- MQTT weather support, Open-Meteo model selection, location fallback, multi-day
  forecasts, and high/low temperature display (`9d768a3`, `5f6eced`,
  `206753a`, `3735f26`, `d9ea209`).
- Airplanes command sends all aircraft without truncation (`7403c1e`); keeps
  single-message output (`46d3fab`).
- CI log-injection regression check (`ce4fa8e`); lint gates for ruff, mypy, eslint,
  and shellcheck (`e1cf2eb` / `a12797f`).

### Changed

- **Upgraded `meshcore` to `>= 2.3.6`**, which also supplies upstream fixes for:
  - `can't convert negative int to unsigned` on flood contacts (issue #126) — the
    library now converts `out_path_len == -1` to `255` before packing. Commit
    `ba52c3b` adds belt-and-braces defensive wire-field rebuilding in
    `_ensure_contact_meshcore_path_encoding`.
  - `KeyError('msg_hash')` asyncio parser spam (issue #83) — the new
    `meshcore_parser.py` guards with `'msg_hash' in l`.
- `max_response_hops` default in shipped config templates lowered from 10 → 7
  (issue #161).
- `requires-python` raised to `>= 3.10` (Python 3.9 dropped; `meshcore >= 2.3.6`
  requires 3.10+). Ruff target bumped to `py310`, CI matrix now covers 3.11, 3.12,
  and 3.13.
- Web-viewer subscription handlers are silent; the navbar indicator reflects socket
  state (`1ee84f2`).
- Scheduler now uses `add_done_callback` (fire-and-forget) instead of blocking
  `future.result(timeout=X)` to avoid TimeoutError spam and loop stalls (BUG-015).
- Command aliases moved from global `[Aliases]` section to per-command `aliases =`
  keys (`14d3c0c`).
- Channel messages now reserve an extra 10-byte budget for regional flood scope
  (`4ee2079`).
- Web-viewer password is emphasized but no longer strictly required (`8b6ccc9`).
- Configuration docs clarified for monitored channels, `max_response_hops`, and
  public-channel guard (`20c4ea4`, `4bf0929`).
- Discord bridge supports multiple webhooks per channel (`0cd23e8`).

### Fixed

- **#126** (negative `out_path_len`): fixed via `meshcore >= 2.3.6` dep bump plus
  defensive handling in `_ensure_contact_meshcore_path_encoding`.
- **#83** (`KeyError('msg_hash')` asyncio spam): fixed via `meshcore >= 2.3.6` dep
  bump.
- Web-viewer status-ack tests now assert the silent UX instead of the removed
  `emit('status', …)` calls (`tests/test_web_viewer.py`).
- `send_advert()` guarded with `asyncio.wait_for(timeout=30)` to prevent event-loop
  lockup (`22e1b2b`, `329905d`).
- `packetcapture` restart storm during radio reconnect (`f09b214`).
- Scheduler `RuntimeError` on threadsafe `future.result` handled (`7b01242`).
- Web-viewer config-item retrieval no longer triggers interpolation errors
  (`ad09e8b`).
- Path length calculation and hash mode in `MessageHandler` corrected (`ba52c3b`).
- Mention handling, reply-match base function, and command-class inheritance fixes
  (`8bea10c`, `9d4b142`, `56be1e7`, `277491f`).
- Path validation hardened (`6e8204c`); scheduler duplicate run + mypy fallback
  types (`8b68644`).
- Shutdown hardened — single stop, viewer cleanup, MQTT log teardown, scheduler
  drain (`e058da4`).
- Discord-bridge channel-key normalization test alignment (`4178371`, `f971e97`).
- BUG-001 .. BUG-029 — see `BUGS.md` v0.9.0 section for the full list.

### Security

- SSRF hardening in outbound HTTP (`54aeb28`) with explicit CGN-network check in
  `validate_external_url` (`2a80f76`).
- Log-injection sanitization applied to user-supplied log lines (`54aeb28`); CI
  regression check added (`ce4fa8e`).
- `allow_local_smtp` flag for opt-in local SMTP relay usage (`54aeb28`).
- SMTP SSRF guard import restored in `scheduler.py` (`c543cac`).
- CSRF protection in the web viewer (`3a9f710`).

### Infrastructure

- Initial test suite, pytest timeouts, coverage threshold, and tracking files
  (`9de9230`, `ba32acc`, `c95ddf6`).
- Test-coverage expansion for commands, web viewer, and infrastructure (`9be5166`).
- MQTT live-test framework and packet fixtures (`a667e3c`).
- Per-test timeout in `pytest.ini` to prevent CI hangs (`d7cf0d5`).
- Makefile + virtual-environment bootstrap (`c2149bc`).

### Documentation

- README, config example, `docs/configuration.md`, and BUGS.md updated throughout
  v0.9.0.
- Discord integration, kg7qin integration notes (`f2936be`, `de6279c`).

[Unreleased]: https://github.com/agessaman/meshcore-bot/compare/v1.3.2...HEAD
[1.3.2]: https://github.com/agessaman/meshcore-bot/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/agessaman/meshcore-bot/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/agessaman/meshcore-bot/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/agessaman/meshcore-bot/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/agessaman/meshcore-bot/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/agessaman/meshcore-bot/compare/v0.9.3...v1.0.0
[0.9.3]: https://github.com/agessaman/meshcore-bot/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/agessaman/meshcore-bot/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/agessaman/meshcore-bot/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/agessaman/meshcore-bot/compare/v0.8.3...v0.9.0
