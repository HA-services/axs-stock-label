"""Helpers shared by the label models: settings and differences between Odoo versions."""
from odoo import release

MAJOR = release.version_info[0]
PARAM_PREFIX = 'axs_stock_label.'
DEFAULTS = {'default_quantity': 1}


def get_param(env, key):
    params = env['ir.config_parameter'].sudo()
    getter = params.get_param if hasattr(params, 'get_param') else params.get_str
    value = getter(PARAM_PREFIX + key)
    try:
        return int(float(value)) if value not in (None, False, '') else DEFAULTS[key]
    except ValueError:
        return DEFAULTS[key]


def set_param(env, key, value):
    params = env['ir.config_parameter'].sudo()
    setter = params.set_param if hasattr(params, 'set_param') else params.set_str
    setter(PARAM_PREFIX + key, value)


def is_unit_uom(env, uom):
    """True when quantities in this unit of measure count pieces, so one label per piece makes sense."""
    if not uom:
        return True
    unit = env.ref('uom.product_uom_unit', raise_if_not_found=False)
    if unit and uom == unit:
        return True
    if 'category_id' in uom._fields:
        return bool(unit) and uom.category_id == unit.category_id
    # Odoo 19 and later: units are related to a reference unit instead of a category
    related = uom
    while related and 'relative_uom_id' in related._fields and related.relative_uom_id:
        related = related.relative_uom_id
    return bool(unit) and related == unit


def ean13_valid(value):
    if not value or len(value) != 13 or not value.isdigit():
        return False
    digits = [int(c) for c in value]
    total = sum(digits[i] * (3 if i % 2 else 1) for i in range(12))
    return (10 - total % 10) % 10 == digits[12]


def groups_field(env):
    """Name of the groups field of res.users: renamed in Odoo 19."""
    return 'group_ids' if 'group_ids' in env['res.users']._fields else 'groups_id'
