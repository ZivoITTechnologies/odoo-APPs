# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
from odoo.tools import human_size


def hsize(size):
    """human_size() that also renders 0 bytes (Odoo returns False for 0)."""
    return human_size(size or 0) or '0 bytes'
