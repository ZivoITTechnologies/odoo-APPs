# ZivoIT Cloud Vault (Odoo 20)

Transparent multi-cloud storage for Odoo attachments: offload, mirror, encrypt, verify, share and back up.

* Connectors: Amazon S3 & S3 compatible (MinIO, Wasabi, B2, R2, Spaces...), Google Drive / Shared Drives,
  OneDrive / SharePoint, Dropbox, Azure Blob (SAS), WebDAV (Nextcloud, ownCloud, Synology, QNAP, TrueNAS),
  server directory / NAS mount.
* Menu: Cloud Vault > Configuration > Cloud Storages, then Tiering Rules.
* Tests: `odoo-bin -d <db> -u zivoit_cloud_vault --test-tags /zivoit_cloud_vault --stop-after-init`

Support: info@zivoit.com - https://www.zivoit.com
