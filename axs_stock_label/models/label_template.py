from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

LABEL_TYPES = [('product', 'Product'), ('lot', 'Lot/Serial Number'), ('package', 'Package'), ('location', 'Location')]


class AxlLabelTemplate(models.Model):
    _name = 'axl.label.template'
    _description = 'Label Template'
    _order = 'label_type, sequence, id'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', 'Company', help='Leave empty to share the template between companies.')
    label_type = fields.Selection(LABEL_TYPES, 'Label Type', required=True, default='product')
    is_default = fields.Boolean('Default for this Type', help='Template proposed first for this label type.')

    # page and grid
    layout = fields.Selection([('sheet', 'Sheet with several labels'), ('roll', 'One label per page (label printer)')],
                              required=True, default='sheet')
    page_width = fields.Float('Page Width (mm)', default=210.0)
    page_height = fields.Float('Page Height (mm)', default=297.0)
    label_width = fields.Float('Label Width (mm)', required=True, default=70.0)
    label_height = fields.Float('Label Height (mm)', required=True, default=36.0)
    columns = fields.Integer(default=3)
    rows = fields.Integer(default=8)
    margin_top = fields.Float('Top Margin (mm)', default=4.5)
    margin_left = fields.Float('Left Margin (mm)', default=0.0)
    spacing_h = fields.Float('Horizontal Gap (mm)', default=0.0)
    spacing_v = fields.Float('Vertical Gap (mm)', default=0.0)
    padding = fields.Float('Inner Padding (mm)', default=2.0)
    border = fields.Boolean('Print Border', help='Draw the outline of each label, useful on plain paper.')
    font_size = fields.Float('Font Size (pt)', default=9.0)
    labels_per_page = fields.Integer(compute='_compute_labels_per_page')

    # content
    show_name = fields.Boolean('Product Name', default=True)
    show_code = fields.Boolean('Internal Reference', default=True)
    show_attributes = fields.Boolean('Variant Attributes', default=True)
    show_price = fields.Boolean('Price')
    pricelist_id = fields.Many2one('product.pricelist', 'Pricelist',
                                   help='Price shown on the label. Leave empty to use the sales price of the product.')
    show_lot = fields.Boolean('Lot/Serial Number', default=True)
    show_expiry = fields.Boolean('Expiration Date', help='Shown when lots have an expiration date.')
    show_package = fields.Boolean('Package', default=True)
    show_location = fields.Boolean('Location', default=True)
    show_company = fields.Boolean('Company Name')
    show_date = fields.Boolean('Print Date')
    custom_text = fields.Char('Additional Text', translate=True, help='Short text printed on every label.')
    show_barcode = fields.Boolean('Barcode', default=True)
    barcode_type = fields.Selection([('auto', 'Automatic (EAN-13 when valid, otherwise Code 128)'),
                                     ('Code128', 'Code 128'), ('EAN13', 'EAN-13'), ('QR', 'QR code')],
                                    'Barcode Type', default='auto', required=True)
    barcode_fallback = fields.Boolean('Use Internal Reference Without Barcode', default=True,
                                      help='Products without a barcode get a barcode of their internal reference.')
    barcode_height = fields.Float('Barcode Height (mm)', default=10.0)
    show_barcode_text = fields.Boolean('Barcode Digits', default=True)
    paperformat_id = fields.Many2one('report.paperformat', 'Paper Format', readonly=True, copy=False,
                                     ondelete='set null')

    @api.depends('layout', 'columns', 'rows')
    def _compute_labels_per_page(self):
        for template in self:
            template.labels_per_page = max(template.columns, 1) * max(template.rows, 1) \
                if template.layout == 'sheet' else 1

    @api.onchange('layout', 'label_width', 'label_height')
    def _onchange_layout(self):
        if self.layout == 'roll':
            self.page_width, self.page_height = self.label_width, self.label_height
            self.columns = self.rows = 1
            self.margin_top = self.margin_left = self.spacing_h = self.spacing_v = 0.0
        elif self.page_width == self.label_width and self.page_height == self.label_height:
            self.page_width, self.page_height = 210.0, 297.0

    @api.constrains('page_width', 'page_height', 'label_width', 'label_height', 'columns', 'rows', 'margin_top',
                    'margin_left', 'spacing_h', 'spacing_v', 'layout', 'font_size', 'padding', 'barcode_height')
    def _check_dimensions(self):
        for t in self:
            if min(t.label_width, t.label_height, t.font_size) <= 0:
                raise ValidationError(_('Label sizes and the font size must be positive.'))
            if min(t.margin_top, t.margin_left, t.spacing_h, t.spacing_v, t.padding, t.barcode_height) < 0:
                raise ValidationError(_('Margins, gaps, padding and barcode height cannot be negative.'))
            if t.layout == 'sheet':
                if t.columns < 1 or t.rows < 1:
                    raise ValidationError(_('A sheet needs at least one column and one row.'))
                width = t.margin_left + t.columns * t.label_width + (t.columns - 1) * t.spacing_h
                height = t.margin_top + t.rows * t.label_height + (t.rows - 1) * t.spacing_v
                if width > t.page_width + 0.01 or height > t.page_height + 0.01:
                    raise ValidationError(_(
                        'The labels of "%(name)s" do not fit on the page: %(w).1f x %(h).1f mm needed, the page is '
                        '%(pw).1f x %(ph).1f mm.', name=t.name, w=width, h=height, pw=t.page_width, ph=t.page_height))

    # ------------------------------------------------------------------ paper format

    def _axl_paperformat_values(self):
        self.ensure_one()
        roll = self.layout == 'roll'
        return {
            'name': 'Labels: %s' % self.name,
            'format': 'custom',
            'page_width': int(round(self.label_width if roll else self.page_width)),
            'page_height': int(round(self.label_height if roll else self.page_height)),
            'orientation': 'Portrait',
            'margin_top': 0.0, 'margin_bottom': 0.0, 'margin_left': 0.0, 'margin_right': 0.0,
            'header_line': False, 'header_spacing': 0, 'dpi': 96, 'disable_shrinking': True,
        }

    def _axl_sync_paperformat(self):
        Paperformat = self.env['report.paperformat'].sudo()
        for template in self:
            values = template._axl_paperformat_values()
            if template.paperformat_id:
                template.paperformat_id.sudo().write(values)
            else:
                template.sudo().with_context(axl_no_sync=True).paperformat_id = Paperformat.create(values)

    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        templates._axl_sync_paperformat()
        return templates

    def write(self, vals):
        result = super().write(vals)
        if not self.env.context.get('axl_no_sync'):
            self._axl_sync_paperformat()
        return result

    def unlink(self):
        formats = self.mapped('paperformat_id')
        result = super().unlink()
        formats.sudo().unlink()
        return result

    def copy(self, default=None):
        default = dict(default or {}, is_default=False)
        default.setdefault('name', _('%s (copy)', self.name))
        return super().copy(default)

    @api.model
    def _axl_default(self, label_type):
        company = self.env.company
        domain = [('label_type', '=', label_type), ('company_id', 'in', [company.id, False])]
        return self.search(domain, order='is_default desc, sequence, id', limit=1)
