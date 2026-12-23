import re

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.axs_stock_label.models.tools import ean13_valid, groups_field, set_param


def storable(env):
    if 'is_storable' in env['product.template']._fields:
        return {'type': 'consu', 'is_storable': True}
    return {'detailed_type': 'product'}


def media_boxes(pdf):
    """Page sizes of a PDF, in millimetres."""
    boxes = re.findall(rb'/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]', pdf)
    return [(round(float(w) * 25.4 / 72), round(float(h) * 25.4 / 72)) for w, h in boxes]


@tagged('post_install', '-at_install', 'axs_stock_label')
class TestStockLabel(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        set_param(cls.env, 'default_quantity', '1')
        cls.stock = cls.env.ref('stock.stock_location_stock')
        cls.shelf = cls.env['stock.location'].create({'name': 'Shelf A1', 'location_id': cls.stock.id,
                                                       'barcode': 'WH-A1'})
        cls.kg = cls.env.ref('uom.product_uom_kgm')
        cls.attribute = cls.env['product.attribute'].create({'name': 'Size QA', 'value_ids': [
            (0, 0, {'name': 'S'}), (0, 0, {'name': 'L'})]})
        cls.shirt = cls.env['product.template'].create(dict(storable(cls.env), name='Shirt QA', list_price=20.0, attribute_line_ids=[(0, 0, {
            'attribute_id': cls.attribute.id, 'value_ids': [(6, 0, cls.attribute.value_ids.ids)]})]))
        cls.mug = cls.env['product.product'].create(dict(storable(cls.env), name='Mug QA', default_code='MUG-1',
                                                         barcode='5901234123457', list_price=12.5))
        cls.flour = cls.env['product.product'].create(dict(storable(cls.env), name='Flour QA', default_code='FL-1',
                                                           uom_id=cls.kg.id, **({'uom_po_id': cls.kg.id} if 'uom_po_id' in cls.env['product.template']._fields else {})))
        cls.serial = cls.env['product.product'].create(dict(storable(cls.env), name='Drill QA', tracking='lot'))
        cls.lot = cls.env['stock.lot'].create({'name': 'LOT-QA-1', 'product_id': cls.serial.id,
                                               'company_id': cls.env.company.id})
        Quant = cls.env['stock.quant']
        Quant._update_available_quantity(cls.mug, cls.stock, 7)
        Quant._update_available_quantity(cls.mug, cls.shelf, 3)
        Quant._update_available_quantity(cls.flour, cls.stock, 12.5)
        field = groups_field(cls.env)
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        cls.stock_user = Users.create({'name': 'Stock User QA', 'login': 'axl_user',
                                       field: [(6, 0, [cls.env.ref('stock.group_stock_user').id])]})
        cls.stock_manager = Users.create({'name': 'Stock Manager QA', 'login': 'axl_manager',
                                          field: [(6, 0, [cls.env.ref('stock.group_stock_manager').id])]})
        cls.employee = Users.create({'name': 'Employee QA', 'login': 'axl_employee',
                                     field: [(6, 0, [cls.env.ref('base.group_user').id])]})
        cls.a4 = cls.env.ref('axs_stock_label.template_product_a4_21')
        cls.move_uom = 'uom_id' if 'uom_id' in cls.env['stock.move']._fields else 'product_uom'
        cls.line_uom = 'uom_id' if 'uom_id' in cls.env['stock.move.line']._fields else 'product_uom_id'
        cls.roll = cls.env.ref('axs_stock_label.template_product_50x38')

    def _wizard(self, model, records, **values):
        ctx = {'active_model': model, 'active_ids': records.ids}
        return self.env['axl.label.wizard'].with_context(**ctx).create(values)

    def _render(self, wizard, html=False):
        ref = 'axs_stock_label.action_report_labels_html' if html else 'axs_stock_label.action_report_labels'
        report = self.env['ir.actions.report'].with_context(force_report_rendering=True)
        if html:
            return report._render_qweb_html(ref, wizard.ids)[0].decode()
        return report._render_qweb_pdf(ref, wizard.ids)[0]

    # ------------------------------------------------------------------ templates

    def test_templates(self):
        Template = self.env['axl.label.template']
        for label_type in ('product', 'lot', 'package', 'location'):
            self.assertTrue(Template._axl_default(label_type), label_type)
        self.assertEqual(Template._axl_default('product'), self.a4)
        self.assertEqual(self.a4.labels_per_page, 21)
        self.assertEqual((self.a4.paperformat_id.page_width, self.a4.paperformat_id.page_height), (210, 297))
        self.assertEqual((self.roll.paperformat_id.page_width, self.roll.paperformat_id.page_height), (50, 38))
        self.roll.write({'label_width': 60, 'page_width': 60})
        self.assertEqual(self.roll.paperformat_id.page_width, 60, 'the paper format follows the template')
        with self.assertRaises(ValidationError):
            self.a4.write({'columns': 4})
        with self.assertRaises(ValidationError):
            self.a4.write({'label_height': -1})
        copy = self.a4.copy()
        self.assertFalse(copy.is_default)
        self.assertNotEqual(copy.paperformat_id, self.a4.paperformat_id)
        paperformat = copy.paperformat_id
        copy.unlink()
        self.assertFalse(paperformat.exists())

    # ------------------------------------------------------------------ sources

    def test_from_products(self):
        wizard = self._wizard('product.template', self.shirt)
        self.assertEqual(wizard.label_type, 'product')
        self.assertEqual(wizard.template_id, self.a4)
        self.assertEqual(len(wizard.line_ids), 2, 'one line per variant')
        set_param(self.env, 'default_quantity', '3')
        wizard = self._wizard('product.product', self.mug | self.flour)
        self.assertEqual(wizard.line_ids.mapped('quantity'), [3, 3])
        self.assertEqual(wizard.total_labels, 6)

    def test_from_picking(self):
        receipt_type = self.env.ref('stock.picking_type_in')
        supplier = self.env.ref('stock.stock_location_suppliers')
        moves = []
        for product, qty in ((self.mug, 5), (self.flour, 2.5), (self.serial, 2)):
            values = {'product_id': product.id, 'product_uom_qty': qty, self.move_uom: product.uom_id.id,
                      'location_id': supplier.id, 'location_dest_id': self.stock.id}
            if 'name' in self.env['stock.move']._fields:
                values['name'] = product.name
            moves.append((0, 0, values))
        picking = self.env['stock.picking'].create({'picking_type_id': receipt_type.id, 'location_id': supplier.id,
                                                    'location_dest_id': self.stock.id, 'move_ids': moves})
        picking.action_confirm()
        wizard = self._wizard('stock.picking', picking)
        self.assertEqual(wizard.picking_qty_type, 'demand')
        quantities = {line.product_id: line.quantity for line in wizard.line_ids}
        self.assertEqual(quantities, {self.mug: 5, self.flour: 1, self.serial: 2},
                         'one label per unit, one label for a weight')
        self.assertEqual(set(wizard.line_ids.mapped('picking_id')), {picking})
        # done quantities with a lot
        drill_move = picking.move_ids.filtered(lambda m: m.product_id == self.serial)
        line = drill_move.move_line_ids[:1]
        if not line:
            line = self.env['stock.move.line'].create({
                'move_id': drill_move.id, 'picking_id': picking.id, 'product_id': self.serial.id,
                self.line_uom: self.serial.uom_id.id, 'location_id': supplier.id,
                'location_dest_id': self.stock.id})
        qty_field = 'qty_done' if 'qty_done' in line._fields else 'quantity'
        line.write({'lot_id': self.lot.id, qty_field: 1})
        mug_line = picking.move_ids.filtered(lambda m: m.product_id == self.mug).move_line_ids
        mug_line.write({qty_field: 3})
        wizard.picking_qty_type = 'done'
        wizard.action_apply_picking_qty()
        by_product = {l.product_id: l for l in wizard.line_ids if l.move_line_id}
        self.assertEqual(by_product[self.serial].lot_id, self.lot)
        self.assertEqual(by_product[self.serial].quantity, 1)
        self.assertEqual(by_product[self.mug].quantity, 3)
        pdf = self._render(wizard)
        self.assertTrue(pdf.startswith(b'%PDF'))

    def test_from_quants_lots_scrap_and_moves(self):
        quant = self.env['stock.quant'].search([('product_id', '=', self.mug.id), ('location_id', '=', self.shelf.id)])
        wizard = self._wizard('stock.quant', quant)
        self.assertEqual((wizard.line_ids.location_id, wizard.line_ids.quantity), (self.shelf, 3))
        quant.inventory_quantity = 9
        self.assertEqual(self._wizard('stock.quant', quant).line_ids.quantity, 9, 'counted quantity of the adjustment')
        wizard = self._wizard('stock.lot', self.lot)
        self.assertEqual(wizard.label_type, 'lot')
        self.assertEqual(wizard.template_id.label_type, 'lot')
        self.assertEqual(wizard.line_ids.lot_id, self.lot)
        html = self._render(wizard, html=True)
        self.assertIn('LOT-QA-1', html)
        if 'stock.scrap' in self.env:
            scrap = self.env['stock.scrap'].create({'product_id': self.mug.id, 'scrap_qty': 2,
                                                    'product_uom_id': self.mug.uom_id.id, 'location_id': self.stock.id})
            wizard = self._wizard('stock.scrap', scrap)
            self.assertEqual((wizard.line_ids.scrap_id, wizard.line_ids.quantity), (scrap, 2))
        values = {'product_id': self.mug.id, 'product_uom_qty': 4, self.move_uom: self.mug.uom_id.id,
                  'location_id': self.stock.id, 'location_dest_id': self.shelf.id}
        if 'name' in self.env['stock.move']._fields:
            values['name'] = 'QA move'
        move = self.env['stock.move'].create(values)
        wizard = self._wizard('stock.move', move)
        self.assertEqual((wizard.line_ids.move_id, wizard.line_ids.quantity, wizard.line_ids.location_id),
                         (move, 4, self.shelf), 'stock moves, which are also the scrap orders of Odoo 20')
        move_lines = self.env['stock.move.line'].search([('product_id', '=', self.mug.id)], limit=2)
        if move_lines:
            wizard = self._wizard('stock.move.line', move_lines)
            self.assertEqual(len(wizard.line_ids), len(move_lines))

    def test_packages_and_locations(self):
        Package = self.env['stock.package' if 'stock.package' in self.env else 'stock.quant.package']
        single = Package.create({'name': 'PACK-ONE'})
        mixed = Package.create({'name': 'PACK-MIX'})
        Quant = self.env['stock.quant']
        Quant._update_available_quantity(self.mug, self.stock, 4, package_id=single)
        Quant._update_available_quantity(self.mug, self.stock, 1, package_id=mixed)
        Quant._update_available_quantity(self.flour, self.stock, 2, package_id=mixed)
        wizard = self._wizard(Package._name, single | mixed)
        self.assertEqual(wizard.label_type, 'package')
        lines = {l.package_id: l for l in wizard.line_ids}
        self.assertEqual(lines[single].product_id, self.mug)
        self.assertFalse(lines[mixed].product_id, 'no placeholder product for mixed packages')
        html = self._render(wizard, html=True)
        self.assertIn('PACK-MIX', html)
        self.assertIn('2 products', html)
        self.assertIn('Quantity: 4', html)
        wizard = self._wizard('stock.location', self.shelf)
        self.assertEqual(wizard.template_id.barcode_type, 'QR')
        html = self._render(wizard, html=True)
        self.assertIn('Shelf A1', html)
        self.assertIn('WH-A1', html)
        self.assertRegex(html, r'<img[^>]+(data:image/png|/report/barcode)', 'barcode image')

    def test_stock_quantity(self):
        wizard = self._wizard('product.product', self.mug | self.flour)
        wizard.action_set_stock_quantity()
        quantities = {l.product_id: (l.source_qty, l.quantity) for l in wizard.line_ids}
        self.assertEqual(quantities[self.mug], (10.0, 10))
        self.assertEqual(quantities[self.flour], (12.5, 1))
        wizard.location_ids = self.shelf
        wizard.action_set_stock_quantity()
        self.assertEqual({l.product_id: l.quantity for l in wizard.line_ids}[self.mug], 3)
        wizard.write({'location_ids': [(5, 0, 0)], 'set_quantity': 2})
        wizard.action_set_all()
        self.assertEqual(wizard.line_ids.mapped('quantity'), [2, 2])
        wizard.line_ids[0].quantity = 3
        wizard.line_ids[1].quantity = 1
        wizard.action_select_none()
        self.assertEqual(wizard.total_labels, 0)
        wizard.action_select_all()
        wizard.line_ids[1].quantity = 0
        wizard.action_remove_empty()
        self.assertEqual(len(wizard.line_ids), 1)

    # ------------------------------------------------------------------ pages and content

    def test_pages_and_pdf(self):
        wizard = self._wizard('product.product', self.mug)
        wizard.line_ids.quantity = 25
        self.assertEqual(wizard.page_count, 2)
        pages = wizard._axl_pages()
        self.assertEqual([len(p) for p in pages], [21, 4])
        self.assertEqual((pages[0][0]['left'], pages[0][0]['top']), (16.5, 17.0))
        self.assertEqual(pages[0][4]['left'], 16.5 + 57 + 3, 'second column')
        wizard.start_position = 20
        pages = wizard._axl_pages()
        self.assertEqual([len(p) for p in pages], [2, 21, 2], 'skips the labels already used on the sheet')
        self.assertEqual(pages[0][0]['top'], 17 + 6 * 38.0)
        pdf = self._render(wizard)
        boxes = media_boxes(pdf)
        self.assertEqual(len(boxes), 3)
        self.assertTrue(all(box == (210, 297) for box in boxes), boxes)
        wizard.write({'template_id': self.roll.id, 'start_position': 1})
        wizard.line_ids.quantity = 3
        boxes = media_boxes(self._render(wizard))
        self.assertEqual(boxes, [(50, 38)] * 3, 'one page per label on a label printer')
        with self.assertRaises(UserError):
            wizard.write({'template_id': self.a4.id, 'start_position': 22})
            wizard.action_print()

    def test_content_barcode_and_price(self):
        self.assertTrue(ean13_valid('5901234123457'))
        self.assertFalse(ean13_valid('4006381333932'))
        pricelist = self.env['product.pricelist'].create({'name': 'QA prices', 'item_ids': [
            (0, 0, {'applied_on': '0_product_variant', 'product_id': self.mug.id, 'compute_price': 'fixed',
                    'fixed_price': 9.99})]})
        template = self.a4.copy({'show_price': True, 'pricelist_id': pricelist.id, 'show_company': True,
                                 'custom_text': 'Made in QA', 'show_date': True})
        wizard = self._wizard('product.product', self.mug | self.flour, template_id=template.id)
        mug, flour = (wizard._axl_label(l) for l in wizard.line_ids.sorted(lambda l: l.product_id.name)[::-1])
        self.assertEqual((mug['barcode'], mug['symbology']), ('5901234123457', 'EAN13'))
        self.assertIn('9.99', mug['price'])
        self.assertEqual(mug['custom'], 'Made in QA')
        self.assertTrue(mug['company'] and mug['date'])
        self.assertEqual((flour['barcode'], flour['symbology']), ('FL-1', 'Code128'), 'internal reference fallback')
        template.barcode_fallback = False
        self.assertFalse(wizard._axl_label(wizard.line_ids.filtered(lambda l: l.product_id == self.flour))['barcode'])
        template.barcode_type = 'QR'
        self.assertEqual(wizard._axl_label(wizard.line_ids[:1])['symbology'], 'QR')
        variant = self.shirt.product_variant_ids[:1]
        wizard = self._wizard('product.product', variant)
        self.assertTrue(wizard._axl_label(wizard.line_ids)['subtitle'], 'variant attributes')
        html = self._render(wizard, html=True)
        self.assertIn('Shirt QA', html)

    def test_checks(self):
        wizard = self._wizard('product.product', self.mug)
        wizard.line_ids.quantity = 0
        with self.assertRaises(UserError):
            wizard.action_print()
        wizard.line_ids.quantity = 1
        wizard.template_id = self.env.ref('axs_stock_label.template_location_100x50')
        with self.assertRaises(UserError):
            wizard.action_print()
        wizard.template_id = self.a4
        action = wizard.action_print()
        self.assertEqual(action['report_name'], 'axs_stock_label.report_labels')
        self.assertEqual(wizard.action_preview()['report_type'], 'qweb-html')
        empty = self.env['axl.label.wizard'].create({'label_type': 'lot', 'template_id': self.env.ref(
            'axs_stock_label.template_lot_50x38').id, 'line_ids': [(0, 0, {'product_id': self.mug.id, 'quantity': 1})]})
        with self.assertRaises(UserError):
            empty.action_print()

    # ------------------------------------------------------------------ security and settings

    def test_security(self):
        wizard = self.env['axl.label.wizard'].with_user(self.stock_user).with_context(
            active_model='product.product', active_ids=self.mug.ids).create({})
        self.assertEqual(wizard.total_labels, 1)
        self.assertTrue(wizard.action_print())
        with self.assertRaises(AccessError):
            self.env['axl.label.template'].with_user(self.stock_user).create({'name': 'No'})
        self.env['axl.label.template'].with_user(self.stock_manager).create({'name': 'Manager template'})
        with self.assertRaises(AccessError):
            self.env['axl.label.wizard'].with_user(self.employee).create({})
        other = self.env['res.company'].create({'name': 'Other QA company'})
        private = self.a4.copy({'company_id': other.id})
        self.assertNotIn(private, self.env['axl.label.template'].with_user(self.stock_manager).search([]))

    def test_settings(self):
        settings = self.env['res.config.settings'].create({'axl_default_quantity': 4})
        settings.execute()
        self.assertEqual(self.env['res.config.settings'].create({}).axl_default_quantity, 4)
        self.assertEqual(self._wizard('product.product', self.mug).line_ids.quantity, 4)
