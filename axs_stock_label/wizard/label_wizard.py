import math

from odoo import _, api, fields, models, tools
from odoo.exceptions import UserError

from ..models.label_template import LABEL_TYPES
from ..models.tools import ean13_valid, get_param, is_unit_uom

SOURCES = {
    'product.template': 'product', 'product.product': 'product', 'stock.picking': 'product',
    'stock.quant': 'product', 'stock.scrap': 'product', 'stock.move': 'product', 'stock.move.line': 'product',
    'stock.lot': 'lot',
    'stock.quant.package': 'package', 'stock.location': 'location',
}


def done_qty(record):
    """Done quantity of a move or move line: renamed in Odoo 17."""
    for name in ('qty_done', 'quantity_done', 'quantity'):
        if name in record._fields:
            return record[name]
    return 0.0


def uom_of(record):
    """Unit of measure of a move, move line, quant or scrap: renamed uom_id in Odoo 20."""
    for name in ('uom_id', 'product_uom_id', 'product_uom'):
        if name in record._fields:
            return record[name]
    return record.env['uom.uom']


class AxlLabelLine(models.TransientModel):
    _name = 'axl.label.line'
    _description = 'Label to Print'
    _order = 'sequence, id'

    wizard_id = fields.Many2one('axl.label.wizard', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    selected = fields.Boolean('Print', default=True)
    product_id = fields.Many2one('product.product', 'Product')
    lot_id = fields.Many2one('stock.lot', 'Lot/Serial Number', domain="[('product_id', '=', product_id)]")
    package_id = fields.Many2one('stock.quant.package', 'Package')
    location_id = fields.Many2one('stock.location', 'Location')
    picking_id = fields.Many2one('stock.picking', 'Transfer')
    scrap_id = fields.Many2one('stock.scrap', 'Scrap Order')
    move_id = fields.Many2one('stock.move')
    move_line_id = fields.Many2one('stock.move.line')
    source_qty = fields.Float('Document Quantity', digits='Product Unit of Measure')
    uom_id = fields.Many2one('uom.uom', 'Unit')
    quantity = fields.Integer('Labels', default=1)

    @api.onchange('product_id')
    def _onchange_product(self):
        self.uom_id = self.product_id.uom_id
        if self.lot_id and self.lot_id.product_id != self.product_id:
            self.lot_id = False


class AxlLabelWizard(models.TransientModel):
    _name = 'axl.label.wizard'
    _description = 'Print Labels'

    label_type = fields.Selection(LABEL_TYPES, required=True, default='product')
    template_id = fields.Many2one('axl.label.template', 'Template', required=True,
                                  domain="[('label_type', '=', label_type)]")
    layout = fields.Selection(related='template_id.layout')
    labels_per_page = fields.Integer(related='template_id.labels_per_page')
    line_ids = fields.One2many('axl.label.line', 'wizard_id', 'Labels')
    start_position = fields.Integer('Start at Label', default=1,
                                    help='Skip the labels already used on the first sheet. Labels are counted from '
                                         'left to right, then top to bottom.')
    sort_by = fields.Selection([('document', 'Document order'), ('product', 'Product'), ('location', 'Location')],
                               'Sort Labels', default='document', required=True)
    picking_ids = fields.Many2many('stock.picking', string='Transfers')
    from_picking = fields.Boolean(compute='_compute_from_picking')
    picking_qty_type = fields.Selection([('demand', 'Demand'), ('done', 'Done')], 'Quantity From',
                                        help='Demand prints one label per unit ordered, Done one label per unit '
                                             'processed, with the lot or serial number of each line.')
    location_ids = fields.Many2many('stock.location', string='Stock Locations',
                                    domain=[('usage', '=', 'internal')],
                                    help='Leave empty to count the stock of all internal locations.')
    stock_type = fields.Selection([('on_hand', 'On hand'), ('available', 'Available'), ('forecast', 'Forecasted')],
                                  'Stock Quantity', default='on_hand', required=True)
    set_quantity = fields.Integer('Labels per Line', default=1)
    total_labels = fields.Integer(compute='_compute_totals')
    page_count = fields.Integer('Pages', compute='_compute_totals')

    @api.depends('picking_ids')
    def _compute_from_picking(self):
        for wizard in self:
            wizard.from_picking = bool(wizard.picking_ids)

    @api.depends('line_ids.quantity', 'line_ids.selected', 'template_id', 'start_position')
    def _compute_totals(self):
        for wizard in self:
            total = sum(line.quantity for line in wizard.line_ids if line.selected and line.quantity > 0)
            wizard.total_labels = total
            per_page = max(wizard.template_id.labels_per_page, 1)
            offset = max(wizard.start_position - 1, 0) if wizard.template_id.layout == 'sheet' else 0
            wizard.page_count = math.ceil((total + offset) / per_page) if total else 0

    # ------------------------------------------------------------------ lines from documents

    def _axl_labels_for(self, product, qty):
        """Labels proposed for a quantity: one per unit for pieces, otherwise one per line."""
        if qty <= 0:
            return 0
        if is_unit_uom(self.env, product.uom_id):
            return int(math.ceil(qty - 1e-6))
        return 1

    @api.model
    def _axl_package_quants(self, package):
        """Content of a package, including packages inside it (nested packages exist from Odoo 19)."""
        return package.contained_quant_ids if 'contained_quant_ids' in package._fields else package.quant_ids

    def _axl_picking_lines(self, pickings, qty_type):
        lines = []
        for picking in pickings:
            for move in picking.move_ids.filtered(lambda m: m.state != 'cancel' and m.product_id):
                if qty_type == 'done' and move.move_line_ids:
                    for ml in move.move_line_ids:
                        qty = done_qty(ml)
                        lines.append({'product_id': ml.product_id.id, 'lot_id': ml.lot_id.id,
                                      'package_id': (ml.result_package_id or ml.package_id).id,
                                      'location_id': ml.location_dest_id.id, 'picking_id': picking.id,
                                      'move_id': move.id, 'move_line_id': ml.id, 'source_qty': qty,
                                      'uom_id': uom_of(ml).id,
                                      'quantity': self._axl_labels_for(ml.product_id, qty)})
                else:
                    qty = move.product_uom_qty if qty_type != 'done' else done_qty(move)
                    lines.append({'product_id': move.product_id.id, 'location_id': move.location_dest_id.id,
                                  'picking_id': picking.id, 'move_id': move.id, 'source_qty': qty,
                                  'uom_id': uom_of(move).id,
                                  'quantity': self._axl_labels_for(move.product_id, qty)})
        return lines

    @api.model
    def _axl_lines_from(self, model, records):
        default_qty = get_param(self.env, 'default_quantity')
        if model == 'product.template':
            return [{'product_id': p.id, 'uom_id': p.uom_id.id, 'quantity': default_qty}
                    for p in records.mapped('product_variant_ids')]
        if model == 'product.product':
            return [{'product_id': p.id, 'uom_id': p.uom_id.id, 'quantity': default_qty} for p in records]
        if model == 'stock.quant':
            lines = []
            for quant in records:
                qty = quant.inventory_quantity if quant.inventory_quantity_set else quant.quantity
                lines.append({'product_id': quant.product_id.id, 'lot_id': quant.lot_id.id,
                              'package_id': quant.package_id.id, 'location_id': quant.location_id.id,
                              'source_qty': qty, 'uom_id': uom_of(quant).id,
                              'quantity': self._axl_labels_for(quant.product_id, qty)})
            return lines
        if model == 'stock.move':
            lines = []
            for move in records.filtered('product_id'):
                qty = done_qty(move) if move.state == 'done' else move.product_uom_qty
                lines.append({'product_id': move.product_id.id, 'location_id': move.location_dest_id.id,
                              'picking_id': move.picking_id.id, 'move_id': move.id, 'source_qty': qty,
                              'uom_id': uom_of(move).id, 'quantity': self._axl_labels_for(move.product_id, qty)})
            return lines
        if model == 'stock.scrap':  # axl-scrap
            return [{'product_id': s.product_id.id, 'lot_id': s.lot_id.id, 'package_id': s.package_id.id,
                     'location_id': s.location_id.id, 'scrap_id': s.id, 'source_qty': s.scrap_qty,
                     'uom_id': uom_of(s).id, 'quantity': self._axl_labels_for(s.product_id, s.scrap_qty)}
                    for s in records]
        if model == 'stock.move.line':
            lines = []
            for ml in records:
                qty = done_qty(ml)
                lines.append({'product_id': ml.product_id.id, 'lot_id': ml.lot_id.id,
                              'package_id': (ml.result_package_id or ml.package_id).id,
                              'location_id': ml.location_dest_id.id, 'picking_id': ml.picking_id.id,
                              'move_line_id': ml.id, 'source_qty': qty, 'uom_id': uom_of(ml).id,
                              'quantity': self._axl_labels_for(ml.product_id, qty)})
            return lines
        if model == 'stock.lot':
            return [{'product_id': lot.product_id.id, 'lot_id': lot.id, 'uom_id': lot.product_id.uom_id.id,
                     'quantity': 1} for lot in records]
        if model == 'stock.quant.package':
            lines = []
            for package in records:
                products = self._axl_package_quants(package).mapped('product_id')
                lines.append({'package_id': package.id, 'location_id': package.location_id.id,
                              'product_id': products.id if len(products) == 1 else False, 'quantity': 1})
            return lines
        if model == 'stock.location':
            return [{'location_id': loc.id, 'quantity': 1} for loc in records]
        return []

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        context = self.env.context
        model = context.get('active_model')
        ids = context.get('active_ids') or ([context['active_id']] if context.get('active_id') else [])
        label_type = context.get('axl_label_type') or SOURCES.get(model) or values.get('label_type') or 'product'
        values['label_type'] = label_type
        if 'template_id' in fields_list and not values.get('template_id'):
            values['template_id'] = self.env['axl.label.template']._axl_default(label_type).id
        if model in SOURCES and ids:
            records = self.env[model].browse(ids).exists()
            if model == 'stock.picking':
                qty_type = 'done' if all(p.state == 'done' for p in records) else 'demand'
                values.update(picking_ids=[(6, 0, records.ids)], picking_qty_type=qty_type)
                lines = self._axl_picking_lines(records, qty_type)
            else:
                lines = self._axl_lines_from(model, records)
            values['line_ids'] = [(0, 0, dict(line, sequence=i)) for i, line in enumerate(lines)]
        return values

    @api.onchange('picking_qty_type')
    def _onchange_picking_qty_type(self):
        if self.picking_ids and self.picking_qty_type:
            pickings = self.picking_ids._origin if hasattr(self.picking_ids, '_origin') else self.picking_ids
            lines = self._axl_picking_lines(pickings, self.picking_qty_type)
            self.line_ids = [(5, 0, 0)] + [(0, 0, dict(line, sequence=i)) for i, line in enumerate(lines)]

    @api.onchange('label_type')
    def _onchange_label_type(self):
        if self.template_id.label_type != self.label_type:
            self.template_id = self.env['axl.label.template']._axl_default(self.label_type)

    # ------------------------------------------------------------------ buttons

    def _axl_reopen(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form',
                'views': [(False, 'form')], 'target': 'new', 'name': _('Print Labels'),
                'context': dict(self.env.context, active_model=False, active_ids=False, active_id=False)}

    def action_apply_picking_qty(self):
        self.ensure_one()
        if self.picking_ids:
            lines = self._axl_picking_lines(self.picking_ids, self.picking_qty_type or 'demand')
            self.line_ids = [(5, 0, 0)] + [(0, 0, dict(line, sequence=i)) for i, line in enumerate(lines)]
        return self._axl_reopen()

    def action_set_stock_quantity(self):
        """Labels for the stock of each product in the chosen locations."""
        self.ensure_one()
        lines = self.line_ids.filtered('product_id')
        if not lines:
            raise UserError(_('Add products to the list first.'))
        field = {'on_hand': 'qty_available', 'available': 'free_qty', 'forecast': 'virtual_available'}[self.stock_type]
        products = lines.mapped('product_id')
        if self.location_ids:
            products = products.with_context(location=self.location_ids.ids)
        quantities = {product.id: product[field] for product in products}
        for line in lines:
            qty = quantities.get(line.product_id.id, 0.0)
            line.write({'source_qty': qty, 'uom_id': line.product_id.uom_id.id,
                        'quantity': self._axl_labels_for(line.product_id, qty)})
        return self._axl_reopen()

    def action_set_all(self):
        self.ensure_one()
        self.line_ids.write({'quantity': max(self.set_quantity, 0)})
        return self._axl_reopen()

    def action_select_all(self):
        self.line_ids.write({'selected': True})
        return self._axl_reopen()

    def action_select_none(self):
        self.line_ids.write({'selected': False})
        return self._axl_reopen()

    def action_remove_empty(self):
        self.line_ids.filtered(lambda l: l.quantity <= 0 or not l.selected).unlink()
        return self._axl_reopen()

    def _axl_check(self):
        self.ensure_one()
        if not self.template_id:
            raise UserError(_('Choose a label template.'))
        if self.template_id.label_type != self.label_type:
            raise UserError(_('The template "%s" is not made for this type of label.', self.template_id.name))
        if not self.total_labels:
            raise UserError(_('There is nothing to print: set a number of labels on at least one selected line.'))
        if self.template_id.layout == 'sheet' and not 1 <= self.start_position <= self.template_id.labels_per_page:
            raise UserError(_('The start position must be between 1 and %s.', self.template_id.labels_per_page))
        if self.label_type in ('product', 'lot') and self.line_ids.filtered(
                lambda l: l.selected and l.quantity > 0 and not l.product_id):
            raise UserError(_('Every product label needs a product.'))
        if self.label_type == 'lot' and self.line_ids.filtered(lambda l: l.selected and l.quantity > 0 and not l.lot_id):
            raise UserError(_('Every lot label needs a lot or serial number.'))
        if self.label_type == 'package' and self.line_ids.filtered(
                lambda l: l.selected and l.quantity > 0 and not l.package_id):
            raise UserError(_('Every package label needs a package.'))
        if self.label_type == 'location' and self.line_ids.filtered(
                lambda l: l.selected and l.quantity > 0 and not l.location_id):
            raise UserError(_('Every location label needs a location.'))

    def action_print(self):
        self._axl_check()
        return self.env.ref('axs_stock_label.action_report_labels').report_action(self, config=False)

    def action_preview(self):
        self._axl_check()
        return self.env.ref('axs_stock_label.action_report_labels_html').report_action(self, config=False)

    # ------------------------------------------------------------------ rendering

    def _axl_barcode(self, value):
        template = self.template_id
        if not value or not template.show_barcode:
            return False, False
        value = str(value).strip()
        if template.barcode_type == 'QR':
            return value, 'QR'
        if template.barcode_type in ('auto', 'EAN13') and ean13_valid(value):
            return value, 'EAN13'
        return value, 'Code128'

    def _axl_price(self, product):
        template = self.template_id
        if not template.show_price or not product:
            return False
        pricelist = template.pricelist_id
        if pricelist:
            price = pricelist._get_product_price(product, 1.0)
            currency = pricelist.currency_id
        else:
            price = product.lst_price
            currency = product.currency_id or self.env.company.currency_id
        return tools.format_amount(self.env, price, currency)

    def _axl_label(self, line):
        """Content of one label, as plain values for the report."""
        t = self.template_id
        product, lot, package, location = line.product_id, line.lot_id, line.package_id, line.location_id
        label = {'title': '', 'subtitle': '', 'lines': [], 'barcode': False, 'symbology': False, 'big': ''}
        if self.label_type == 'product':
            label['title'] = product.name if t.show_name else ''
            if t.show_attributes and product.product_template_attribute_value_ids:
                label['subtitle'] = ', '.join(product.product_template_attribute_value_ids.mapped('name'))
            if t.show_code and product.default_code:
                label['lines'].append(product.default_code)
            barcode = product.barcode or (product.default_code if t.barcode_fallback else False)
        elif self.label_type == 'lot':
            label['title'] = product.name if t.show_name else ''
            if t.show_code and product.default_code:
                label['lines'].append(product.default_code)
            label['big'] = lot.name
            barcode = lot.name
        elif self.label_type == 'package':
            label['big'] = package.name
            quants = self._axl_package_quants(package)
            products = quants.mapped('product_id')
            if len(products) == 1:
                label['title'] = products.name if t.show_name else ''
                label['lines'].append(_('Quantity: %(qty)s %(uom)s', qty='%g' % sum(quants.mapped('quantity')),
                                        uom=products.uom_id.name))
            elif products:
                label['title'] = _('%s products', len(products))
            barcode = package.name
        else:
            label['big'] = location.complete_name or location.name
            barcode = location.barcode or location.complete_name
        if self.label_type in ('product', 'lot'):
            if self.label_type == 'product' and t.show_lot and lot:
                label['lines'].append(_('Lot/Serial: %s', lot.name))
            expiry = getattr(lot, 'expiration_date', False) if lot else False
            if t.show_expiry and expiry:
                label['lines'].append(_('Expires: %s', tools.format_date(self.env, expiry)))
            if t.show_package and package:
                label['lines'].append(_('Package: %s', package.name))
        if self.label_type != 'location' and t.show_location and location:
            label['lines'].append(location.complete_name or location.name)
        label['price'] = self._axl_price(product) if self.label_type == 'product' else False
        label['company'] = (line.product_id.company_id or self.env.company).name if t.show_company else False
        label['date'] = tools.format_date(self.env, fields.Date.context_today(self)) if t.show_date else False
        label['custom'] = t.custom_text or False
        label['barcode'], label['symbology'] = self._axl_barcode(barcode)
        return label

    def _axl_sorted_lines(self):
        lines = self.line_ids.filtered(lambda l: l.selected and l.quantity > 0)
        if self.sort_by == 'product':
            return lines.sorted(lambda l: (l.product_id.display_name or '', l.lot_id.name or '', l.id))
        if self.sort_by == 'location':
            return lines.sorted(lambda l: (l.location_id.complete_name or '', l.product_id.display_name or '', l.id))
        return lines.sorted(lambda l: (l.sequence, l.id))

    def _axl_pages(self):
        """Pages of the document: each page is a list of labels with their position in millimetres."""
        self.ensure_one()
        t = self.template_id
        labels = []
        for line in self._axl_sorted_lines():
            content = self._axl_label(line)
            labels.extend([content] * line.quantity)
        if t.layout == 'roll':
            return [[dict(label, left=0.0, top=0.0)] for label in labels]
        per_page = max(t.labels_per_page, 1)
        slots = [None] * max(self.start_position - 1, 0) + labels
        pages = []
        for start in range(0, len(slots), per_page):
            page = []
            for index, label in enumerate(slots[start:start + per_page]):
                if label is None:
                    continue
                column, row = index % t.columns, index // t.columns
                page.append(dict(label, left=t.margin_left + column * (t.label_width + t.spacing_h),
                                 top=t.margin_top + row * (t.label_height + t.spacing_v)))
            pages.append(page)
        return pages
