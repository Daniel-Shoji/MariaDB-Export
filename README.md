# MariaDB Export

MariaDB Export is a [Home Assistant](https://www.home-assistant.io/) custom integration, built for [HACS](https://www.hacs.xyz/), that writes recorder history out of MariaDB or MySQL.

It reads states, events, hourly statistics, 5-minute statistics, and recorder runs. It can also run one read-only `SELECT` against the same database. You download the result from a page in Home Assistant, and the browser saves the file on that device. Nothing is kept in the config directory, and nothing in this integration writes to the recorder tables.

Home Assistant 2025.1 or newer is required. The integration targets the current recorder schema (entity ids in `states_meta`, attributes in `state_attributes`, times as UTC Unix timestamps) and older schemas that still store `entity_id` and attributes on `states`.

## Install with HACS

1. Publish this repository on GitHub, or use your fork.
2. In HACS, open **Integrations**, then **Custom repositories**.
3. Add the repository URL and choose category **Integration**.
4. Download **MariaDB Export**.
5. Restart Home Assistant.
6. Go to **Settings → Devices & services → Add integration** and choose **MariaDB Export**.

Documentation and the issue tracker point at [Daniel-Shoji/MariaDB-Export](https://github.com/Daniel-Shoji/MariaDB-Export). The click-by-click path from the HACS link to the first export file is in [SETUP.md](SETUP.md).

## Install by hand

Copy `custom_components/mariadb_export` into your Home Assistant `config/custom_components` directory. Restart, then add the integration. Home Assistant installs `PyMySQL` from the manifest.

## Connect

Use a dedicated account that can only read the recorder database:

```sql
CREATE USER 'ha_export'@'%' IDENTIFIED BY 'a long password';
GRANT SELECT ON homeassistant.* TO 'ha_export'@'%';
FLUSH PRIVILEGES;
```

The config flow can also use the recorder URL that is already in Home Assistant. That password is read when an export runs and is not copied into this integration. The recorder account can write, so the read-only user above is the better choice.

On the options screen you can change:

- the default file format
- the row limit used when the download page leaves the limit blank (default 250000, maximum 2000000)
- the statement timeout in seconds (`0` leaves the query uncapped)

The **Last export** sensor reports `idle`, `running`, `success`, or `error`, plus the downloaded file name, row count, and whether the file was cut off by the limit. Its `download_page` attribute is the page you open to save a file.

## Download history

Open the download page at the same hostname you use to log in to Home Assistant. The address is on the **Last export** sensor, and it looks like this:

`https://homeassistant.local:8123/api/mariadb_export/ENTRY_ID`

Choose a dataset and choose **Download to this device**. The browser saves the CSV, JSON, or JSON Lines file on that phone or computer. Home Assistant does not keep the file in the config directory. While the file is being built it sits in a temporary folder on the Home Assistant machine, and that folder is deleted when the browser finishes receiving it.

Times are UTC. If you leave both start and end empty, the page uses a recent window: 1 day of states or events, 31 days of hourly statistics, 2 days of 5-minute statistics, or 365 days of recorder runs. The end is exclusive.

`changed_only` keeps rows where the state value changed and leaves out attribute-only updates. In the current schema, `last_changed_ts` is null when it is the same as `last_updated_ts`; the CSV still fills `last_changed` with that time and keeps the raw `last_changed_ts` empty so you can tell the two cases apart.

For statistics, an entity id is used as the statistic id. `state_changed` is stored in `states`, not in `events`.

A custom read is one `SELECT`, chosen by setting the dataset to `custom` and filling in the SQL box.

When the sensor says the download was truncated, open the page again with the same start and end, and set the resume fields to `last_time` and `last_id`.

Custom SQL has to be one `SELECT` or `WITH` query. `INSERT`, `UPDATE`, `DELETE`, `INTO OUTFILE`, `SLEEP`, and a second statement are rejected before they are sent. That check is a backstop. The read-only account is what actually protects the database. Words such as `update` and `delete` are rejected even inside an otherwise valid `SELECT`, including when they are used as identifiers.

## Files

| Dataset | What it contains |
| --- | --- |
| `states` | One row per recorded state. `entity_id`, `state`, optional attribute JSON, and UTC times. |
| `events` | Recorder events other than `state_changed`, with optional event data. |
| `statistics` | Hourly long-term statistics, including `mean`, `min`, `max`, `state`, and `sum`. |
| `statistics_short_term` | The same columns, for 5-minute statistics. |
| `recorder_runs` | When Home Assistant started and stopped. |
| `custom` | The columns returned by your `SELECT`. |

`mean_type` is written as `none`, `arithmetic`, or `circular`, with the original integer in `mean_type_value`. Context ids are included only when **Include context** is on, as hexadecimal strings.

## Develop

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

The export engine under `custom_components/mariadb_export/exporter` has no Home Assistant import, and the tests cover it without a running database. GitHub Actions also runs hassfest and the HACS validation action.
