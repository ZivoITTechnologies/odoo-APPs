# DropShip Control Tower AI: Supplier API

Suppliers with their own software can update orders, tracking, delivery status and stock
in your Odoo without using the portal.

## 1. Give the supplier a key

1. Open the supplier contact in Odoo and go to the **Dropship Supplier** tab.
2. Tick **Dropship Supplier** if it is not ticked.
3. Click **Generate API Key** (DropShip Manager rights needed) and share the key with the supplier securely.

Each key only works for that supplier's own purchase orders. Generate a new key at any time
to replace the old one.

## 2. How to call the API

- Method: `POST`
- Body: JSON
- Header: `X-Api-Key: <the supplier's key>` and `Content-Type: application/json`
- Base URL: your Odoo address, for example `https://erp.example.com`
- With more than one database on the server, add `?db=<database name>` to the URL.

Every answer is JSON with `"ok": true` on success. Errors return `"ok": false` and an `error` code:
`invalid_api_key` (401), `invalid_json` (400), `po_not_found` or `shipment_not_found` (404),
`no_dropship_transfer` (409).

## 3. Endpoints

### Accept or reject an order

`POST /zivo_dropship/api/v1/ack`

```json
{"po": "P00012", "decision": "accept"}
{"po": "P00012", "decision": "reject", "reason": "Out of stock"}
```

Answer: `{"ok": true, "po": "P00012", "ack_state": "acknowledged"}`

### Add a tracking number

`POST /zivo_dropship/api/v1/tracking`

```json
{"po": "P00012", "carrier": "delhivery", "tracking": "1489276530124", "eta": "2026-12-10"}
```

Carriers: `bluedart`, `delhivery`, `dtdc`, `ecom`, `xpressbees`, `shiprocket`, `shree_maruti`,
`indiapost`, `fedex`, `dhl`, `ups`, `usps`, `other`. Send one call per package.

Answer: `{"ok": true, "shipment_id": 7, "valid": true, "message": "Format OK for Delhivery"}`

### Update delivery status

`POST /zivo_dropship/api/v1/status`

```json
{"tracking": "1489276530124", "status": "delivered", "location": "Mumbai", "description": "Signed by customer"}
```

Status values: `in_transit`, `out_for_delivery`, `delivered`, `exception`, `returned`, `info`.

Answer: `{"ok": true, "state": "delivered"}`

### Update stock and cost

`POST /zivo_dropship/api/v1/stock`

```json
{"lines": [{"sku": "DS-KETTLE", "qty": 300, "cost": 870, "lead_days": 1}]}
```

`sku` is your product's Internal Reference in Odoo. Up to 5,000 lines per call.

Answer: `{"ok": true, "updated": 1, "unknown_skus": []}`

## 4. Example with curl

```bash
curl -X POST "https://erp.example.com/zivo_dropship/api/v1/tracking" \
  -H "Content-Type: application/json" \
  -H "X-Api-Key: YOUR_SUPPLIER_KEY" \
  -d '{"po": "P00012", "carrier": "delhivery", "tracking": "1489276530124", "eta": "2026-12-10"}'
```

Support: info@zivoit.com · www.zivoit.com
