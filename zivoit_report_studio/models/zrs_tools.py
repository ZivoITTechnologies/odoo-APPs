# -*- coding: utf-8 -*-
"""Safety helpers shared by the QWeb builder, the Excel builder and the importers.

Everything a designer types ends up inside a QWeb template, and QWeb expressions are
Python. The rule of this module is therefore simple: user input never becomes an
expression directly. Field paths are resolved against the ORM field by field, domains are
parsed with ``ast.literal_eval`` and re-serialised with ``repr``, colours are matched by a
strict regex, and free text is inserted as escaped text nodes by lxml.
"""
import ast
import re

from odoo.exceptions import ValidationError
from odoo.fields import Domain

PATH_SEGMENT_RE = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')
COLOR_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}){1,2}$')
PLACEHOLDER_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}')

RELATIONAL_TYPES = ('many2one', 'one2many', 'many2many')
X2MANY_TYPES = ('one2many', 'many2many')
NUMERIC_TYPES = ('integer', 'float', 'monetary')
BINARY_TYPES = ('binary', 'image')
FORBIDDEN_FIELDS = {'password', 'password_crypt', 'new_password', 'api_key', 'totp_secret', 'signup_token'}


def resolve_path(env, model_name, path, allow_x2many_middle=False):
    """Resolve a dotted field path on ``model_name``.

    :returns: tuple (field, owner_model_name, fields_chain)
    :raises ValidationError: when the path is invalid
    """
    if not path or not isinstance(path, str):
        raise ValidationError(env._("A field path is required."))
    if model_name not in env:
        raise ValidationError(env._("Model %s is not installed.", model_name))
    segments = path.strip().split('.')
    current = model_name
    chain = []
    field = None
    for index, segment in enumerate(segments):
        if not PATH_SEGMENT_RE.match(segment) or segment.startswith('__'):
            raise ValidationError(env._("Invalid field path: %s", path))
        if segment in FORBIDDEN_FIELDS:
            raise ValidationError(env._("Field %s cannot be used in reports.", segment))
        model = env[current]
        field = model._fields.get(segment)
        if field is None:
            raise ValidationError(env._("Field '%(field)s' does not exist on model %(model)s (path: %(path)s).",
                                    field=segment, model=current, path=path))
        chain.append(field)
        if index < len(segments) - 1:
            if field.type not in RELATIONAL_TYPES:
                raise ValidationError(env._("Field '%(field)s' in path %(path)s is not a relation.",
                                        field=segment, path=path))
            if field.type in X2MANY_TYPES and not allow_x2many_middle:
                raise ValidationError(env._("Path %s goes through a one2many / many2many field; "
                                        "use a table block for lines.", path))
            current = field.comodel_name
    owner = chain[-1].model_name
    return field, owner, chain


def is_valid_path(env, model_name, path):
    try:
        resolve_path(env, model_name, path)
        return True
    except ValidationError:
        return False


def path_expr(var, path):
    """Return the python expression ``var.a.b`` for an already validated path."""
    return '%s.%s' % (var, path.strip())


def parent_expr(var, path):
    segments = path.strip().split('.')
    if len(segments) == 1:
        return var
    return '%s.%s' % (var, '.'.join(segments[:-1]))


def parse_domain(env, model_name, domain_str):
    """Parse a domain typed by a user and return a canonical python literal string.

    Returns ``''`` when the domain is empty (meaning: no condition).
    """
    if not domain_str or not domain_str.strip() or domain_str.strip() in ('[]', '()'):
        return ''
    try:
        value = ast.literal_eval(domain_str.strip())
    except (ValueError, SyntaxError) as e:
        raise ValidationError(env._("Invalid domain %(domain)s: %(error)s", domain=domain_str, error=e))
    if not isinstance(value, (list, tuple)):
        raise ValidationError(env._("A domain must be a list, e.g. [('state', '=', 'sale')]."))
    value = _normalize_literal(value, env)
    try:
        dom = Domain(value)
        env[model_name].sudo()._search(dom)
    except Exception as e:  # noqa: BLE001 - any error means the domain is unusable
        raise ValidationError(env._("Invalid domain %(domain)s for model %(model)s: %(error)s",
                                domain=domain_str, model=model_name, error=e))
    return repr(value)


def _normalize_literal(value, env=None):
    if isinstance(value, tuple):
        return tuple(_normalize_literal(v, env) for v in value)
    if isinstance(value, list):
        return [_normalize_literal(v, env) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise ValidationError(env._("Unsupported value in domain: %s", value) if env is not None
                          else "Unsupported value in domain: %s" % (value,))


def check_color(value, label, env=None):
    if value and not COLOR_RE.match(value):
        translate = env._ if env is not None else (lambda msg, **kw: msg % kw)
        raise ValidationError(translate("%(label)s must be a hex colour like #1F3B73, got %(value)s",
                                label=label, value=value))
    return value


def placeholders(text):
    return PLACEHOLDER_RE.findall(text or '')


def split_placeholders(text):
    """Split a text into a list of ('text', str) / ('field', path) tokens."""
    tokens = []
    pos = 0
    for match in PLACEHOLDER_RE.finditer(text or ''):
        if match.start() > pos:
            tokens.append(('text', text[pos:match.start()]))
        tokens.append(('field', match.group(1)))
        pos = match.end()
    if pos < len(text or ''):
        tokens.append(('text', text[pos:]))
    return tokens


def safe_int(value, default=0, minimum=None, maximum=None):
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value
