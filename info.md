# MariaDB Export

Export Home Assistant recorder history from MariaDB or MySQL to CSV, JSON, or JSON Lines.

Open the download page from the Last export sensor. The browser saves the file on that device. The integration does not keep a copy in the config directory, and it only sends `SELECT` statements. Use a database account with `SELECT` grants.

## Setup

Add the repository to HACS as an integration, download **MariaDB Export**, and restart Home Assistant. Then add the integration.

Choose **Use the recorder database** to read the URL Home Assistant already uses, or enter a host, database, and read-only user. A read-only account is the safer choice:

```sql
CREATE USER 'ha_export'@'%' IDENTIFIED BY 'a long password';
GRANT SELECT ON homeassistant.* TO 'ha_export'@'%';
FLUSH PRIVILEGES;
```

## Download

Open the `download_page` address from the **Last export** sensor at the same hostname you use to log in. `localhost` and another hostname are different logins. Choose the dataset and press **Download to this device**.

Datasets: `states`, `events`, `statistics`, `statistics_short_term`, `recorder_runs`, and `custom`.

Leave the times empty to use a recent window, or set start and end. `end` is exclusive and times are UTC. `custom` runs one `SELECT`. When the sensor says the file was truncated, download again with the resume fields set to `last_time` and `last_id`.

There is no export action, and no file is stored under the config directory.
