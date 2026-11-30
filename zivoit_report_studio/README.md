# ZivoIT Report Studio AI (Odoo 19)

No-code designer for PDF reports, Excel exports and barcode / QR labels on any Odoo model.
Author: Zivo IT Technologies (Shrisampadha Private Limited) - https://www.zivoit.com - info@zivoit.com
License: OPL-1 - Price: 350 USD

## Installation
1. Copy the `zivoit_report_studio` folder into your custom addons path.
2. Restart Odoo, update the Apps list and install **Report Studio AI**.
3. Admin users are Report Studio *Administrators*. Give the *Designer* right to power users
   (Settings > Users > Report Studio).

Requirements: Odoo 19.0 (Community, Enterprise, Odoo.sh). Python libraries `xlsxwriter` and
`reportlab` (with its PNG backend `rlPyCairo`, as needed by Odoo's own barcodes) are part of the
standard Odoo requirements. PDF printing uses Odoo's standard wkhtmltopdf 0.12.6 (patched Qt).

## Usage
* **Report Studio > Gallery**: pick one of 31 layouts, then *Use this layout*.
* **Report Studio > Generate with AI**: describe the document (and optionally upload an image / PDF
  of your old document). Configure an OpenAI-compatible key in *Settings > Report Studio*;
  without a key the offline Smart Layout engine is used.
* **Designer**: click or drag blocks, edit them in the right panel, *Preview* on a real record,
  *Save* (Ctrl+S), *Publish* to add the report to the Print menu (Action menu for Excel exports).
* Template form: page style, label sizes, Excel mode, scheduled emails, versions, JSON export.

## Tests
```
odoo-bin -d <db> -i zivoit_report_studio --test-enable --test-tags /zivoit_report_studio --stop-after-init
```
52 tests: security of generated templates, rendering, conditions, tables & sums, labels, Excel,
AI engines (mocked API), gallery, versions, JSON import, schedules, HTTP routes and a browser tour
of the designer (needs Chrome and the `websocket-client` Python package).
