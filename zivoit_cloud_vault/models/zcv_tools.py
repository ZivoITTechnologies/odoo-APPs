# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Small helpers shared by the models, and compatibility shims so that the same
code runs on Odoo 19 and Odoo 20."""
from odoo import release
from odoo.tools import human_size

ODOO_MAJOR = release.version_info[0]

try:  # Odoo 20
    from odoo.http.stream import Stream  # noqa: F401
except ImportError:  # Odoo 19
    from odoo.http import Stream  # noqa: F401


def hsize(size):
    """human_size() that also renders 0 bytes (Odoo returns False for 0)."""
    return human_size(size or 0) or '0 bytes'


def icp_get(env, key, default=''):
    ICP = env['ir.config_parameter'].sudo()
    if hasattr(ICP, 'get_str'):
        value = ICP.get_str(key)
    else:
        value = ICP.get_param(key)
    return default if value in (None, False, '') else value


def icp_int(env, key, default=0):
    try:
        return int(icp_get(env, key, default))
    except (TypeError, ValueError):
        return default


def icp_bool(env, key):
    return str(icp_get(env, key, '')).strip().lower() in ('1', 'true', 'yes', 'on')


def icp_set(env, key, value):
    ICP = env['ir.config_parameter'].sudo()
    if hasattr(ICP, 'set_str'):
        ICP.set_str(key, '' if value is None else str(value))
    else:
        ICP.set_param(key, value)


def db_dump(dbname, fileobj, backup_format='zip', with_filestore=True):
    """Dump a database into ``fileobj`` (zip with filestore, or pg_dump custom)."""
    try:  # Odoo 20
        from odoo.modules.db import dump  # noqa: PLC0415
    except ImportError:  # Odoo 19
        from odoo.service.db import dump_db  # noqa: PLC0415
        return dump_db(dbname, fileobj, backup_format=backup_format, with_filestore=with_filestore)
    return dump(dbname, fileobj, backup_format=backup_format, with_filestore=with_filestore)


def column_domain(field_name, builder):
    """Domain whose SQL is ``builder(<SQL of field_name>)`` on Odoo 19 and 20.

    Odoo 20 calls the custom callable with a table object; Odoo 19 calls it
    with (model, alias, query)."""
    from odoo.fields import Domain  # noqa: PLC0415

    def to_sql(*args):
        if len(args) == 1:  # Odoo 20
            return builder(getattr(args[0], field_name))
        model, alias, query = args  # Odoo 19
        return builder(model._field_to_sql(alias, field_name, query))
    return Domain.custom(to_sql=to_sql)


def open_attachment(attachment):
    """Readable binary stream of an attachment content on Odoo 19 and 20."""
    import io  # noqa: PLC0415
    raw = attachment.raw
    if hasattr(raw, 'open'):  # Odoo 20 BinaryValue
        return raw.open()
    return io.BytesIO(raw or b'')
