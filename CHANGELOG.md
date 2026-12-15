# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `smartx_rfid.jobs.print_job`: `PrintJobManager(device_manager)` creates, validates and tracks label jobs (`print_rows`, `print_copies`, `print_epcs`, `print_epc_range`, `print_gtin`, `print_gtin_range`, `print_split`, `print_split_range`, `print_from_tid`, `print_from_tids`, `preview`, `cancel_queue`). EPC serializers by GTIN (SGTIN-96) and split, TID based printing (all reads succeed before anything is queued), strict `{name}` templates that reject ZPL injection, job/label status from the printer events (`job.wait()` and listeners). Examples in `smartx_rfid/jobs/print_job/examples.py` (how to call each method and get jobs) and the interactive `examples/jobs/print_job_suitcase.py`.
- `DeviceManager.add_event_listener` / `remove_event_listener`: extra observers of device events that run before, and do not replace, `event_func`.
- `ZebraPrinter` (`ZEBRA` in `DeviceManager`): Zebra ZD621R (and compatible) driver over ZPL (TCP 9100). Reads model, firmware and serial number on connect (`~HI`, `~HQSN`), polls `~HS` for `status`/`status_info`, tracks print jobs with queue (`print`, `add_to_print_queue`, `write_epc`, `write_user_memory`; RFID failures pause the printer and are reported as `print_error` with the `~HQES` errors), reads EPC/TID/USER with `read_rfid` (`^RFR` + `^HV`, same call as `SATO_SBPL`), and offers `get_error_status`, `get_variable`/`set_variable` (SGD), `get_rfid_power`/`set_rfid_power`, `pause`, `resume`, `cancel_print`, `feed`, `calibrate`, `calibrate_rfid`, `print_config_label` and `restart`. Includes `devices/ZEBRA.json`, the interactive `examples/devices/printer/zebra_suitcase.py` and tests.
- `X714` now covers the whole protocol documented in `devices/RFID/X714/commands.md`: new mixins `ReaderConfigCommands` (power, session, antennas, RF mode, Q, target, scan time, inventory mask, write/read params, buzzer/indicator, GPI, prefix, batch `set_cmd`), `TagCommands` (`read_data`, `write_block`, `erase`, `lock`, `kill`, `write_lock`, `change_password`; irreversible operations require `confirm=True`) and `NetworkCommands` (hotspot, Ethernet, Wi-Fi, webhook), plus `get_tags`, `get_state`, `get_info`, `get_serial`, `ping`, `restart`, `setup_reader`, `get_protected_inventory`. All arguments are validated (`ValueError`) and text values cannot inject extra commands. New optional constructor parameters (`rf_mode`, `read_tid`, `q_value`, `inv_target`, `scan_time`, `write_retry`, `write_power`, `ant_check`, `read_interval`, `gpi_stop_delay`, `buzzer_pwm`, `buzzer_freq`, `indicator_time`, `simple_send_format`, `write_prefix`) are applied on connect when set.
- `X714` publishes structured events for reader responses: `reader_info`, `setting`, `tags_list`, `tag_operation`, `tag_info`, `reader_error`, `gpi`, `antenna_error`, `temperature`, `return_loss`, `config`, `rf_modes_info`, `reader_module_info`, `inventory_config` (unknown messages still arrive as `receive`; Wi-Fi/protected passwords are masked).
- `X714` reader parameters now have real defaults that are always sent on connect, so the reader never keeps stale settings. `reboot()` alias for `restart()`.
- `R700_IOT` follows the full IoT Interface OpenAPI: new mixins `ReaderSettings` (`set_reading_config`, `set_read_power`, `set_session`, `set_rf_mode`, `set_search_mode`, `set_receive_sensitivity`, `set_estimated_tag_population`, `set_fast_id`, `set_antenna`, `set_filters`, `set_tag_memory_reads`, `set_tag_access_password`, `set_power_sweeping`, `set_tag_reporting`, `set_event_fields`, ...; running inventory is restarted automatically), `ReaderApi` (`api_request` plus wrappers for system, time/NTP, region, network, users, GPIs/GPOs, presets, licenses/certificates, tag presence and mqtt/kafka/http-stream/webhook), and `TagCommands` (`read_data`, `write_block`, `erase`, `lock`). New constructor parameters cover the advanced reading config, `verify_ssl` and stream events (`gpi`, `antenna_error`, ...).
- Common RFID API (`get_info`, `get_temperature`, `reboot`, `get_tags`, `clear_tags`, `set_read_power`, `set_session`, `set_rf_mode`, `set_antenna`, `read_data`, `write_block`, `erase`, `lock`, `kill`) with the same names and events in `X714`, `R700_IOT`, `SIMULATOR` and `DeviceManager` (unsupported operations return `(False, "does not support ...")`).
- Generic devices `SERIAL` and `TCP` accept `event_type` (default `receive`), the event type emitted when data arrives.
- `devices/*.json` updated with `_`-prefixed usage examples; new minimal configs `R700_MINIMAL`, `SIMULATOR_MINIMAL`, `SERIAL_MINIMAL`, `TCP_MINIMAL`, `X714_MINIMAL`.

- `smartx_rfid.erp`: `ERPManager(provider, credentials)` with one standardized, async, query-only API for multiple ERPs (`get/list/iter` for orders, products and customers, optional stock). Standardized models (`Order`, `Product`, `Customer`, `StockBalance`, `Page`) are separate from the raw API (`get_raw_*`, `list_raw_*`). Includes `BaseERP` contract for new adapters (`ERPManager.register_provider`), standard exceptions, retry/backoff HTTP client and provider-specific method forwarding. First adapter: `OmieERP` (`app_key`/`app_secret`, `call()` escape hatch, stages and order status). `ERPManager` accepts `url=` (optional when the ERP has a public default). Second adapter: `OnClickERP` (token-only, `url` mandatory, order/product queries, `request()` escape hatch). Includes `examples/erp/omie_example.py` (credentials from `.env`) and tests.
- `SatoSbplPrinter` (`SATO_SBPL` in `DeviceManager`): SATO CL4NX Plus / CL6NX Plus driver over SBPL (TCP 9100). Status polling via `DC2 PG`, tracked print jobs with queue, RFID result (`DC2 PK`), and SBPL-only features: `SbplLabel` builder (scalable fonts, 1D/2D/Aztec/GS1 codes, shapes, form overlays, RFID `<IP0>`), device/sensor/settings queries, `set_settings`, `cancel_print`, file management, feed/reprint/cut and RFID read (`DC2 PJ`). Includes `devices/SATO_SBPL.json`, examples and tests.
- `LoggerManager` can log to a database (`database_url` or `database_manager`, optional `database_model`), alone or together with the file system. Rows are queued and inserted in batches via `DatabaseManager.bulk_insert` in a background thread, with bounded buffering, retry with backoff and poison-row isolation. New helpers: `flush()`, `wait_until_ready()`, `get_stats()`.
- `LoggerManager` defaults `base_filename` to the executed script name.
- `TagList.get_rchlo_counts`, `get_renner_counts` and `get_split_counts` (plus `get_quantity_by_strategy`) count tags grouped by RCHLO SKU, Renner SKU and split product code; invalid EPCs are grouped under `"UNKNOWN"`.

### Fixed

- `TCP` device no longer calls a nonexistent `on_received_cmd` on the timeout path.
- `smartx_rfid.models.log.Logs` no longer subclasses `DeclarativeBase` directly (it failed on import) and has an isolated metadata.

### Changed

- Example configs now ship inside the package: `smartx_rfid/devices/config_examples/*.json` (replaces the root `devices/` folder) and `smartx_rfid/dispatcher/config_examples/*.json`. `DeviceManager` and `EventDispatcher` no longer accept `example_path`; `get_device_types_example`/`get_device_config_example` and `get_example_names`/`get_example_content` read the packaged folders.
- Device `emit_event` now sends a `device` dict `{"name": ..., "serial_number": ...}` as the first `on_event` argument instead of the name string.
- `TagList.add`, `TagList.remove_tags_by_device`, `EventDispatcher.add/add_async` and `WebhookManager.post_event` accept a device dict (strings are converted to `{"name": name}`).
- Tags now include `device_serial_number`.
- Dispatch templates support `{serial_number}`, `{device}` and `{device[key]}`; examples updated.

## [9.0.0] - 2026-04-16

### Changed

- WebhookManager post -> post_events
- post can be custom

## [1.6.0] - 2026-01-16

### Added

- Add Xtrack support

## [1.5.0] - 2026-01-15

### Added

- Add webhook class

## [1.4.0] - 2026-01-15

### Added

- Add database class

## [1.3.0] - 2026-01-15

### Added

- Tid Parser

## [1.1.7] - 2026-01-14

### Added

- Clients
- Help functions

## [0.5.0] - 2026-01-13

### Added

- Add Tag List

## [0.4.0] - 2026-01-13

### Added

- Add R700 Device

## [0.3.0] - 2026-01-13

### Added

- Add X714 Device
- Add device types

## [0.2.0] - 2026-01-13

### Added

- Add TCP Device

## [0.1.0] - 2026-01-12

### Added

- Add Serial Device

## [0.0.0] - 2026-01-12

### Added

- Upload lib to pypl
- First commit to github
