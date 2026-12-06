# Broadcom Clarity PPM Connector for Odoo 19 (`zivoit_clarity_connector`)

Two-way integration between Broadcom Clarity (Clarity PPM / CA PPM) REST API v1 and Odoo 19.

## Install
1. Copy the folder into your addons path, update the apps list, install **Broadcom Clarity PPM Connector**.
2. Clarity PPM ▸ Configuration ▸ Connections ▸ New: Clarity URL, REST context (`ppm`), API client ID and API key.
3. Press **Test Connection**, then **Sync Now**. The scheduled action *Clarity PPM: Scheduled Synchronisation* runs hourly.

## Test without a Clarity licence
```
python3 tests/mock_clarity_server.py 8099      # Clarity REST simulator (key: test-api-key, client: odoo_connector)
odoo-bin -d <db> -i zivoit_clarity_connector --test-tags=/zivoit_clarity_connector --stop-after-init
```

## Webhook
`POST /clarity/webhook/<connection id>` with header `X-Clarity-Token: <token>` and body
`{"object": "project", "id": "<Clarity _internalId>"}` or `{"object": "all"}`.

Support: info@zivoit.com · https://www.zivoit.com
