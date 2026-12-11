# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
{
    'name': 'ZivoIT Cloud Vault - Multi-Cloud Storage, Offload, Mirror & Backup',
    'version': '19.0.1.0.2',
    'summary': 'Transparently tier Odoo attachments to S3, MinIO, Wasabi, R2, Google Drive, '
               'OneDrive, SharePoint, Dropbox, Azure Blob, Nextcloud, WebDAV or NAS - with '
               'client-side encryption, multi-cloud mirroring, integrity audits, secure share '
               'links and cloud database backups. All connectors included.',
    'description': """
ZivoIT Cloud Vault
==================
Move the Odoo filestore to the cloud of your choice without changing how
users work: offloaded files remain regular attachments (previews, emails,
reports and PDF merges keep working).

* 7 storage connectors in one app: Amazon S3 and S3 compatible (MinIO, Wasabi,
  Backblaze B2, Cloudflare R2, DigitalOcean Spaces...), Google Drive and
  Shared Drives, OneDrive and SharePoint, Dropbox, Azure Blob Storage,
  WebDAV (Nextcloud, ownCloud, Synology, QNAP, TrueNAS) and local/NAS mounts.
* Rule based tiering by model, record filter, age, size and MIME type.
* AES-256-GCM client-side encryption, SHA-1 integrity verification.
* Mirroring to a second cloud with automatic read fail-over.
* Time-boxed, resumable job queue (Odoo.sh friendly), local read cache,
  direct presigned delivery, secure share links, scheduled cloud backups,
  and a storage advisor.
""",
    'category': 'Productivity/Documents',
    'author': 'ZivoIT Technologies',
    'maintainer': 'ZivoIT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 129.0,
    'currency': 'USD',
    'depends': ['base', 'mail'],
    'external_dependencies': {'python': ['requests', 'cryptography']},
    'data': [
        'security/zcv_security.xml',
        'security/ir.model.access.csv',
        'security/zcv_rules_v19.xml',
        'data/zcv_data.xml',
        'data/zcv_cron.xml',
        'views/zcv_backend_views.xml',
        'views/zcv_rule_views.xml',
        'views/zcv_blob_views.xml',
        'views/zcv_job_views.xml',
        'views/zcv_backup_views.xml',
        'views/zcv_share_views.xml',
        'views/zcv_advisor_views.xml',
        'views/ir_attachment_views.xml',
        'views/res_config_settings_views.xml',
        'views/zcv_share_templates.xml',
        'views/zcv_menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
    'auto_install': False,
}
