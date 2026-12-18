from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMariwanOrderForm(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.ref('base.main_company')
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.stock_location = cls.warehouse.lot_stock_id
        cls.pricelist = cls.env.ref('mariwan_config.pricelist_uae')
        cls.categ = cls.env.ref('mariwan_config.categ_brake_pads')
        cls.categ.mariwan_landed_cost_estimate = 10.0
        cls.vendor = cls.env['res.partner'].create({
            'name': 'Overseas Vendor', 'is_company': True, 'mariwan_vendor_type': 'overseas'})
        cls.cash_customer = cls.env['res.partner'].create({
            'name': 'Cash Customer', 'is_company': True, 'mariwan_customer_type': 'cash',
            'property_product_pricelist': cls.pricelist.id})
        cls.credit_customer = cls.env['res.partner'].create({
            'name': 'Credit Customer', 'is_company': True, 'mariwan_customer_type': 'credit',
            'credit_limit': 1000.0, 'property_product_pricelist': cls.pricelist.id})
        cls.other_customer = cls.env['res.partner'].create({
            'name': 'Other Customer', 'is_company': True, 'mariwan_customer_type': 'credit',
            'property_product_pricelist': cls.pricelist.id})
        cls.product = cls.env['product.product'].create({
            'name': 'TV 55"', 'is_storable': True, 'categ_id': cls.categ.id,
            'standard_price': 200.0, 'list_price': 300.0,
            'seller_ids': [Command.create({'partner_id': cls.vendor.id, 'price': 200.0})],
        })
        cls.dropship_product = cls.env['product.product'].create({
            'name': 'Tractor', 'is_storable': True, 'categ_id': cls.categ.id,
            'mariwan_fulfilment_type': 'dropship',
            'seller_ids': [Command.create({'partner_id': cls.vendor.id, 'price': 180.0})],
        })
        cls.env['stock.quant']._update_available_quantity(cls.product, cls.stock_location, 10.0)
        cls.delivery_date = fields.Date.today() + timedelta(days=7)

    def _form(self, partner, qty, product=None, **kw):
        return self.env['mariwan.order.form'].create({
            'partner_id': partner.id,
            'delivery_date': self.delivery_date,
            'line_ids': [Command.create({'product_id': (product or self.product).id, 'product_qty': qty, **kw})],
        })

    # 16.2 ------------------------------------------------------------------
    def test_header_defaults_and_validation(self):
        form = self._form(self.credit_customer, 2)
        self.assertTrue(form.name.startswith('OF/'))
        self.assertEqual(form.payment_type, 'credit')
        self.assertEqual(form.order_type, 'stock')
        with self.assertRaises(Exception):
            self.env['mariwan.order.form'].create({'partner_id': self.cash_customer.id})
        with self.assertRaises(Exception), self.cr.savepoint():
            self._form(self.cash_customer, 0)

    def test_salesperson_is_logged_in_user(self):
        officer = self.env['res.users'].create({
            'name': 'Officer', 'login': 'officer_sp_test',
            'group_ids': [Command.set(self.env.ref('mariwan_order_form.group_officer').ids)],
        })
        form = self.env['mariwan.order.form'].with_user(officer).create({
            'partner_id': self.cash_customer.id, 'user_id': self.env.user.id,
            'line_ids': [Command.create({'product_id': self.product.id, 'product_qty': 1})],
        })
        self.assertEqual(form.user_id, officer)
        self.assertFalse(form.can_edit_salesperson)
        with self.assertRaises(UserError):
            form.write({'user_id': self.env.user.id})
        form.with_user(self.env.user).write({'user_id': self.env.user.id})  # Sales Manager may reassign
        self.assertEqual(form.user_id, self.env.user)

    def test_availability_statuses(self):
        line = self._form(self.cash_customer, 4).line_ids
        self.assertEqual((line.on_hand_qty, line.free_qty, line.availability_status), (10, 10, 'available'))
        line = self._form(self.cash_customer, 15).line_ids
        self.assertEqual((line.availability_status, line.shortage_qty), ('partial', 5))
        empty = self.env['product.product'].create({'name': 'Empty', 'is_storable': True})
        line = self._form(self.cash_customer, 1, empty).line_ids
        self.assertEqual(line.availability_status, 'not_available')

    def test_warnings_short_stock_and_credit_stop(self):
        # B4: suggest 'Order for Stock' only when the free qty is short
        self.assertFalse(self._form(self.cash_customer, 4).line_ids._onchange_suggest_fulfilment_type())
        warning = self._form(self.cash_customer, 15).line_ids._onchange_suggest_fulfilment_type()
        self.assertIn('Order for Stock', warning['warning']['message'])
        # A2: credit customer above the limit is warned on selection
        self.assertFalse(self.env['mariwan.order.form'].new(
            {'partner_id': self.credit_customer.id})._onchange_partner_credit_stop())
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.credit_customer.id,
            'invoice_line_ids': [Command.create({'name': 'Old sale', 'quantity': 1, 'price_unit': 1500.0})]})
        invoice.action_post()
        warning = self.env['mariwan.order.form'].new(
            {'partner_id': self.credit_customer.id})._onchange_partner_credit_stop()
        self.assertEqual(warning['warning']['title'], 'Customer on credit stop')

    # 16.3 ------------------------------------------------------------------
    def test_reservation_and_conflicts(self):
        form_a = self._form(self.cash_customer, 6)
        form_a.action_reserve_all()
        self.assertEqual(form_a.state, 'reserved')
        self.assertEqual(form_a.line_ids.reserved_qty, 6)

        form_b = self._form(self.other_customer, 6)
        line_b = form_b.line_ids
        self.assertEqual((line_b.reserved_other_qty, line_b.free_qty, line_b.availability_status), (6, 4, 'partial'))
        form_b.action_check_availability()
        line_b.reserve_qty = 5
        with self.assertRaises(UserError):
            line_b.action_reserve_line()
        form_b.action_reserve_all()
        self.assertEqual(line_b.reserved_qty, 4)

        # A delivery of another customer cannot consume the held stock (R2).
        so = self.env['sale.order'].create({
            'partner_id': self.other_customer.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 5})],
        })
        so.action_confirm()
        self.assertEqual(so.picking_ids.move_ids.quantity, 0)

        # Re-assign (Sales Manager) flags the original Order Form.
        reservation = form_a.reservation_ids
        self.env['mariwan.reservation.reassign'].create({
            'reservation_id': reservation.id, 'quantity': 2, 'target_line_id': line_b.id, 'reason': 'VIP',
        }).action_confirm()
        self.assertTrue(form_a.reservation_flagged)
        self.assertEqual(form_a.line_ids.reserved_qty, 4)
        self.assertEqual(line_b.reserved_qty, 6)

        form_a.action_cancel()
        self.assertFalse(form_a.reservation_ids.filtered(lambda r: r.state == 'active'))

    def test_reserved_detail_popup(self):
        form_a = self._form(self.cash_customer, 3)
        form_a.action_reserve_all()
        so = self.env['sale.order'].create({
            'partner_id': self.other_customer.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 2})],
        })
        so.action_confirm()
        line_c = self._form(self.credit_customer, 1).line_ids
        self.assertEqual(line_c.reserved_other_qty, 5)

        detail = self.env['mariwan.reserved.detail'].browse(line_c.action_view_reserved_others()['res_id'])
        self.assertEqual(detail.total_qty, 5)
        rows = {(r.source, r.partner_id, r.quantity) for r in detail.detail_ids}
        self.assertEqual(rows, {('hold', self.cash_customer, 3), ('delivery', self.other_customer, 2)})
        hold_row = detail.detail_ids.filtered(lambda r: r.source == 'hold')
        self.assertEqual((hold_row.order_form_id, hold_row.delivery_date), (form_a, self.delivery_date))
        self.assertEqual(detail.detail_ids.filtered(lambda r: r.source == 'delivery').sale_order, so.name)

        own = self.env['mariwan.reserved.detail'].browse(form_a.line_ids.action_view_reserved_own()['res_id'])
        self.assertEqual(own.detail_ids.mapped('reference'), form_a.reservation_ids.mapped('name'))

    def test_stock_by_category_report(self):
        self._form(self.cash_customer, 3).action_reserve_all()
        so = self.env['sale.order'].create({
            'partner_id': self.other_customer.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 2})],
        })
        so.action_confirm()
        self.env.flush_all()
        Report = self.env['mariwan.stock.category.report']
        row = Report.search([('product_id', '=', self.product.id), ('warehouse_id', '=', self.warehouse.id)])
        self.assertRecordValues(row, [{
            'categ_id': self.categ.id, 'on_hand_qty': 10, 'delivery_reserved_qty': 2, 'hold_qty': 3,
            'reserved_qty': 5, 'free_qty': 5, 'sale_value': 10 * self.product.list_price,
            'stock_value': 10 * self.product.standard_price,
        }])
        before = Report.formatted_read_group([('categ_id', '=', self.categ.id), ('product_id', '!=', self.product.id)],
                                             ['categ_id'], ['on_hand_qty:sum', 'reserved_qty:sum'])
        totals = Report.formatted_read_group([('categ_id', '=', self.categ.id)], ['categ_id'],
                                             ['on_hand_qty:sum', 'reserved_qty:sum'])
        others = (before[0]['on_hand_qty:sum'], before[0]['reserved_qty:sum']) if before else (0, 0)
        self.assertEqual((totals[0]['on_hand_qty:sum'], totals[0]['reserved_qty:sum']), (others[0] + 10, others[1] + 5))

    def test_stock_analysis_incoming_outgoing(self):
        """Inventory dashboard figures: incoming (confirmed PO), outgoing (confirmed SO), forecast, low stock."""
        self.product.mariwan_min_stock = 15
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 7, 'price_unit': 200})],
        })
        po.button_confirm()
        if po.state != 'purchase':
            po.button_approve()
        so = self.env['sale.order'].create({
            'partner_id': self.other_customer.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 4})],
        })
        so.action_confirm()
        self._form(self.cash_customer, 1).action_reserve_all()
        self.env.flush_all()
        Report = self.env['mariwan.stock.category.report']
        row = Report.search([('product_id', '=', self.product.id), ('warehouse_id', '=', self.warehouse.id)])
        self.assertRecordValues(row, [{
            'on_hand_qty': 10, 'reserved_qty': 5, 'free_qty': 5, 'incoming_qty': 7, 'outgoing_qty': 4,
            'forecast_qty': 10 + 7 - 4 - 1, 'low_stock': True, 'low_stock_count': 1,
        }])
        totals = Report.formatted_read_group([('product_id', '=', self.product.id)], [],
                                             ['incoming_qty:sum', 'low_stock_count:sum'])
        self.assertEqual((totals[0]['incoming_qty:sum'], totals[0]['low_stock_count:sum']), (7, 1))
        # Receiving the PO moves the quantity from Incoming to On Hand
        receipt = po.picking_ids
        receipt.move_ids.quantity = 7
        receipt.move_ids.picked = True
        receipt.button_validate()
        self.env.flush_all()
        Report.invalidate_model()
        self.assertRecordValues(row, [{'on_hand_qty': 17, 'incoming_qty': 0, 'low_stock': False,
                                       'low_stock_count': 0}])
        dashboard = self.env.ref('mariwan_reports.dashboard_inventory', raise_if_not_found=False)
        if dashboard:
            self.assertTrue(dashboard.spreadsheet_data)

    def test_vendor_bill_vat_added_to_cost(self):
        """Not VAT registered: vendor VAT 5% shows on the bill and goes to the expense account."""
        tax = self.env.ref('mariwan_config.tax_vendor_vat_5')
        self.assertEqual((tax.type_tax_use, tax.amount), ('purchase', 5.0))
        self.assertNotIn(tax, self.company.account_purchase_tax_id)
        expense = self.env['account.account'].search([('account_type', '=', 'expense')], limit=1)
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.vendor.id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [Command.create({
                'name': 'Health insurance', 'quantity': 1, 'price_unit': 10000,
                'account_id': expense.id, 'tax_ids': [Command.set(tax.ids)]})],
        })
        bill.action_post()
        self.assertEqual((bill.amount_untaxed, bill.amount_tax, bill.amount_total), (10000, 500, 10500))
        debit = bill.line_ids.filtered(lambda l: l.debit)
        self.assertEqual(debit.account_id, expense)
        self.assertEqual(sum(debit.mapped('debit')), 10500)

    def test_reservation_requires_date(self):
        form = self._form(self.cash_customer, 1)
        form.write({'delivery_date': False})
        form.line_ids.delivery_date = False
        form.action_check_availability()
        with self.assertRaises(UserError):
            form.action_reserve_all()

    def test_expiry_alert(self):
        form = self._form(self.cash_customer, 1)
        form.action_reserve_all()
        form.reservation_ids.delivery_date = fields.Date.today() - timedelta(days=30)
        self.env['mariwan.reservation']._cron_alerts()
        self.assertTrue(form.reservation_ids.expiry_alerted)
        self.assertEqual(form.reservation_ids.state, 'active', "No silent release")
        self.assertTrue(form.activity_ids)

    # 16.8 / 16.7 -------------------------------------------------------------
    def test_pricing_and_no_vat(self):
        form = self._form(self.cash_customer, 3)
        line = form.line_ids
        self.assertEqual(line.total_unit_cost, 200.0)
        self.assertEqual(line.margin_percent, 15.0)
        self.assertEqual(line.price_unit, 230.0)
        self.assertEqual(form.amount_total, 690.0)
        form.action_check_availability()
        form.action_create_quotation()
        order = form.sale_order_ids
        self.assertEqual(order.order_line.price_unit, 230.0)
        self.assertFalse(order.order_line.tax_ids)
        self.assertEqual(order.amount_total, order.amount_untaxed)
        self.assertFalse(self.env['account.tax'].search([('type_tax_use', '=', 'sale')]))
        self.assertEqual(self.env['account.tax'].search([]), self.env.ref('mariwan_config.tax_vendor_vat_5'))

    def test_price_override(self):
        line = self._form(self.cash_customer, 1).line_ids
        officer = self.env['res.users'].create({
            'name': 'Saman', 'login': 'saman_test',
            'group_ids': [Command.set(self.env.ref('mariwan_order_form.group_officer').ids)],
        })
        with self.assertRaises(UserError):
            line.with_user(officer).write({'margin_override': 20.0, 'override_reason': 'x'})
        with self.assertRaises(UserError):
            line.write({'margin_override': 20.0})
        line.write({'margin_override': 20.0, 'override_reason': 'Key account'})
        self.assertTrue(line.is_price_overridden)
        self.assertEqual(line.price_unit, 240.0)

    # 16.6 -------------------------------------------------------------------
    def test_cash_customer_invoice_before_delivery(self):
        form = self._form(self.cash_customer, 2)
        form.action_reserve_all()
        form.action_create_quotation()
        form.action_confirm_order()
        self.assertEqual(form.state, 'confirmed')
        self.assertEqual(form.reservation_ids.state, 'converted')
        order = form.sale_order_ids
        picking = order.picking_ids
        self.assertEqual(picking.move_ids.quantity, 2, "Reservation converted to delivery reservation")
        with self.assertRaises(UserError):
            picking.button_validate()
        invoice = order._create_invoices()
        invoice.action_post()
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})._create_payments()
        self.assertTrue(order.mariwan_delivery_released)
        # Invoiced and paid: the delivery is validated automatically (client request)
        self.assertEqual(picking.state, 'done')
        form._update_progress()
        self.assertEqual(form.state, 'closed')

    def test_invoice_delivers_stock(self):
        """Client request: posting the invoice takes the invoiced quantity out of stock."""
        order = self.env['sale.order'].create({'partner_id': self.other_customer.id, 'order_line': [Command.create({
            'product_id': self.product.id, 'product_uom_qty': 4, 'price_unit': 300.0, 'tax_ids': [Command.clear()]})]})
        order.action_confirm()
        delivery = order.picking_ids
        invoice = order._create_invoices()
        invoice.invoice_line_ids.quantity = 3
        invoice.action_post()
        self.assertEqual(delivery.state, 'done')
        self.assertEqual(delivery.move_ids.quantity, 3)
        self.assertEqual(order.order_line.qty_delivered, 3)
        self.assertEqual(self.product.qty_available, 7)
        backorder = order.picking_ids - delivery
        self.assertEqual((backorder.state, backorder.move_ids.product_uom_qty), ('assigned', 1))
        # Invoicing more than the stock: what is in stock is delivered, the rest is reported on the order
        big = self.env['sale.order'].create({'partner_id': self.other_customer.id, 'order_line': [Command.create({
            'product_id': self.product.id, 'product_uom_qty': 9, 'price_unit': 300.0, 'tax_ids': [Command.clear()]})]})
        big.action_confirm()
        big._create_invoices().action_post()
        self.assertEqual(big.order_line.qty_delivered, 6)
        self.assertEqual(self.product.qty_available, 1, "1 unit stays reserved for the first order's backorder")
        self.assertTrue(big.message_ids.filtered(lambda m: 'not in stock' in (m.body or '')))
        # The setting can be turned off
        self.company.mariwan_deliver_on_invoice = False
        backorder_invoice = order._create_invoices()
        backorder_invoice.action_post()
        self.assertEqual(backorder.state, 'assigned')

    def test_hs_code_kept_on_create(self):
        """Product import / form: the HS code (stored on the variant) is kept when the product is created."""
        template = self.env['product.template'].create({'name': 'Disc HS', 'hs_code': '8708.30'})
        self.assertEqual((template.hs_code, template.product_variant_id.hs_code), ('8708.30', '8708.30'))

    def test_duplicate_part_number_blocked(self):
        """Re-importing a product file must not create a second product with the same part number."""
        self.env['product.template'].create({'name': 'Pad A', 'default_code': 'DUP-001'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['product.template'].create({'name': 'Pad A again', 'default_code': 'DUP-001'})
        archived = self.env['product.template'].create({'name': 'Old pad', 'default_code': 'DUP-002', 'active': False})
        self.env['product.template'].create({'name': 'New pad', 'default_code': 'DUP-002'})
        self.assertFalse(archived.active)

    def test_product_import_updates_and_sets_stock(self):
        """Re-importing the product sheet with a Stock Quantity column skips existing products
        (no duplicate; filled cells are written, empty cells kept), creates new ones and sets the quantity on hand."""
        existing = self.env['product.template'].create({
            'name': 'Pad Old', 'default_code': 'IMP-001', 'is_storable': True, 'list_price': 175.0})
        Template = self.env['product.template'].with_context(import_file=True)
        result = Template.load(
            ['default_code', 'name', 'list_price', 'is_storable', 'mariwan_import_qty'],
            [['IMP-001', '', '', 'True', '24'],
             ['IMP-004', 'Disc Old', '', 'True', ''],
             ['IMP-002', 'Brand New Pad', '50', 'True', '7'],
             ['IMP-003', 'No Stock Pad', '10', 'True', '']])
        self.assertFalse([m for m in result['messages'] if m['type'] == 'error'], result['messages'])
        self.assertEqual(self.env['product.template'].search_count([('default_code', '=', 'IMP-001')]), 1)
        self.assertEqual(existing.name, 'Pad Old', "Empty name cell keeps the name")
        self.assertEqual(existing.list_price, 175.0, "Empty price cell keeps the price")
        price_update = Template.load(['default_code', 'list_price'], [['IMP-001', '199']])
        self.assertFalse(price_update['messages'])
        self.assertEqual(existing.list_price, 199.0, "Filled price updates the existing product")
        self.assertEqual(self.env['product.template'].search_count([('default_code', '=', 'IMP-001')]), 1)
        self.assertEqual(existing.qty_available, 24)
        new = self.env['product.template'].search([('default_code', '=', 'IMP-002')])
        self.assertEqual((new.list_price, new.qty_available), (50.0, 7))
        self.assertEqual(self.env['product.template'].search([('default_code', '=', 'IMP-003')]).qty_available, 0)

    def test_out_of_stock_alert(self):
        manager = self.env['res.users'].create({
            'name': 'Stock Manager', 'login': 'stock_manager_oos_test',
            'group_ids': [Command.set(self.env.ref('stock.group_stock_manager').ids)]})
        product = self.env['product.product'].create({'name': 'Rotor X', 'is_storable': True})
        self.assertFalse(product.mariwan_out_of_stock, "Never had stock: not flagged")
        self.env['stock.quant']._update_available_quantity(product, self.stock_location, 2.0)
        order = self.env['sale.order'].create({'partner_id': self.other_customer.id, 'order_line': [Command.create({
            'product_id': product.id, 'product_uom_qty': 2, 'price_unit': 10.0, 'tax_ids': [Command.clear()]})]})
        order.action_confirm()
        order.picking_ids.move_ids.picked = True
        order.picking_ids.button_validate()
        self.env.invalidate_all()
        self.assertTrue(product.mariwan_out_of_stock)
        self.assertIn(product, self.env['product.product'].search([('mariwan_out_of_stock', '=', True)]))
        alerts = product.product_tmpl_id.activity_ids.filtered(lambda a: a.summary == 'Out of stock')
        self.assertIn(manager, alerts.user_id)
        # Back in stock: the alert is closed
        receipt = self.env['stock.picking'].create({
            'picking_type_id': self.warehouse.in_type_id.id, 'partner_id': self.vendor.id,
            'move_ids': [Command.create({'product_id': product.id, 'product_uom_qty': 5,
                                         'location_id': self.env.ref('stock.stock_location_suppliers').id,
                                         'location_dest_id': self.stock_location.id})]})
        receipt.action_confirm()
        receipt.move_ids.quantity = 5
        receipt.move_ids.picked = True
        receipt.button_validate()
        self.env.invalidate_all()
        self.assertFalse(product.mariwan_out_of_stock)
        self.assertFalse(product.product_tmpl_id.activity_ids.filtered(lambda a: a.summary == 'Out of stock'))

    def test_payment_logged_on_invoice(self):
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.cash_customer.id,
            'invoice_line_ids': [Command.create({'product_id': self.product.id, 'quantity': 1, 'price_unit': 300.0,
                                                 'tax_ids': [Command.clear()]})],
        })
        invoice.action_post()
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({'amount': 100.0})._create_payments()
        log = invoice.message_ids.filtered(lambda m: 'registered' in (m.body or ''))
        self.assertEqual(len(log), 1)
        self.assertIn(payment.name, log.body)
        self.assertIn('100.00', log.body)
        # The payment has a journal entry and reduces the invoice.
        self.assertTrue(payment.move_id)
        self.assertEqual((invoice.amount_residual, invoice.payment_state), (200.0, 'partial'))
        payment.action_cancel()
        self.assertEqual(len(invoice.message_ids.filtered(lambda m: 'cancelled' in (m.body or ''))), 1)

    def test_payment_on_sales_order(self):
        form = self._form(self.cash_customer, 2)
        form.action_check_availability()
        form.action_create_quotation()
        form.action_confirm_order()
        order = form.sale_order_ids
        self.assertEqual((order.mariwan_payment_status, order.mariwan_payment_count), ('not_paid', 0))
        invoice = order._create_invoices()
        invoice.action_post()
        Register = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids)
        first = Register.create({'amount': 50.0})._create_payments()
        order.invalidate_recordset()
        self.assertEqual((order.mariwan_payment_status, order.mariwan_amount_paid), ('partial', 50.0))
        # A payment made outside the invoice, then added from the outstanding credits
        second = self.env['account.payment'].create({
            'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.cash_customer.id,
            'amount': order.amount_total - 50.0, 'journal_id': first.journal_id.id,
            'payment_method_line_id': first.payment_method_line_id.id})
        second.action_post()
        line = second.move_id.line_ids.filtered(lambda l: l.account_type == 'asset_receivable')
        invoice.js_assign_outstanding_line(line.id)
        order.invalidate_recordset()
        self.assertEqual((order.mariwan_payment_status, order.mariwan_payment_count), ('paid', 2))
        self.assertEqual(set(order.action_mariwan_view_payments()['domain'][0][2]), set((first | second).ids))
        for record in (order, invoice):
            log = ' '.join(record.message_ids.mapped('body'))
            self.assertIn(first.name, log)
            self.assertIn(second.name, log)
        second.action_cancel()
        order.invalidate_recordset()
        self.assertEqual((order.mariwan_payment_status, order.mariwan_payment_count), ('partial', 1))
        self.assertTrue(order.message_ids.filtered(lambda m: 'cancelled' in (m.body or '')))

    def test_payment_shared_invoice(self):
        orders = self.env['sale.order']
        for price in (100.0, 50.0):
            orders += orders.create({'partner_id': self.cash_customer.id, 'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': price, 'tax_ids': [Command.clear()]})]})
        orders.action_confirm()
        invoice = orders._create_invoices()
        self.assertEqual(len(invoice), 1)
        invoice.action_post()
        Register = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids)
        Register.create({'amount': 75.0})._create_payments()
        orders.invalidate_recordset()
        self.assertEqual(orders.mapped('mariwan_amount_paid'), [50.0, 25.0])
        self.assertEqual(orders.mapped('mariwan_payment_status'), ['partial', 'partial'])
        self.assertFalse(any(orders.mapped('mariwan_delivery_released')))
        Register.create({})._create_payments()
        orders.invalidate_recordset()
        self.assertEqual(orders.mapped('mariwan_payment_status'), ['paid', 'paid'])
        self.assertTrue(all(orders.mapped('mariwan_delivery_released')))

    def test_full_return_reverses_cogs(self):
        for parts in ((5,), (2, 3)):
            order = self.env['sale.order'].create({'partner_id': self.other_customer.id, 'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': 5, 'price_unit': 300.0, 'tax_ids': [Command.clear()]})]})
            order.action_confirm()
            delivery = order.picking_ids
            delivery.action_assign()
            delivery.move_ids.picked = True
            delivery.button_validate()
            invoice = order._create_invoices()
            invoice.action_post()
            for qty in parts:
                back = self.env['stock.picking'].browse(delivery.action_return()['res_id'])
                back.move_ids.product_uom_qty = qty
                back.mariwan_condition_remarks = 'Returned'
                back.action_confirm()
                back.move_ids.quantity = qty
                back.move_ids.picked = True
                back.button_validate()
                self.assertEqual(back.state, 'done')
                wizard = self.env['account.move.reversal'].with_context(
                    active_model='account.move', active_ids=invoice.ids).create({
                        'journal_id': invoice.journal_id.id, 'reason': 'Return'})
                wizard.refund_moves()
                wizard.new_move_ids.invoice_line_ids.quantity = qty
                wizard.new_move_ids.action_post()
            lines = order.invoice_ids.line_ids.filtered(lambda l: l.display_type == 'cogs')
            for account in lines.account_id:
                self.assertAlmostEqual(sum(lines.filtered(lambda l: l.account_id == account).mapped('balance')), 0.0)
            self.assertEqual((order.mariwan_payment_status, order.mariwan_amount_paid), ('not_paid', 0.0))

    def test_stock_report_vendor_sections(self):
        abro = self.env['res.partner'].create({'name': 'ABRO Test', 'supplier_rank': 1})
        abro.mariwan_stock_section = True
        Group = self.env['mariwan.stock.group']
        root = Group.search([('partner_id', '=', abro.id), ('categ_id', '=', False)])
        self.assertEqual(root.name, 'ABRO TEST')  # shown before ABRO has products
        product = self.env['product.product'].create({
            'name': 'Abro part', 'is_storable': True, 'categ_id': self.categ.id,
            'seller_ids': [Command.create({'partner_id': abro.id, 'price': 5.0})]})
        node = product.mariwan_stock_group_id
        self.assertEqual((node.partner_id, node.categ_id, node.parent_id), (abro, self.categ, root))
        other = self.env['product.category'].create({'name': 'Sprays'})
        product.categ_id = other
        self.assertEqual(product.mariwan_stock_group_id.categ_id, other)
        self.assertFalse(self.product.mariwan_stock_group_id)  # vendor without a section
        found = self.env['product.product'].search([('mariwan_stock_group_id', 'child_of', root.id)])
        self.assertEqual(found, product)
        panel = self.env['product.product'].search_panel_select_range(
            'mariwan_stock_group_id', enable_counters=True, expand=True, search_domain=[('is_storable', '=', True)])
        listed = [v['id'] for v in panel['values']]
        self.assertIn(root.id, listed)
        self.assertIn(product.mariwan_stock_group_id.id, listed)
        old_node = Group.search([('partner_id', '=', abro.id), ('categ_id', '=', self.categ.id)])
        self.assertNotIn(old_node.id, listed)  # the category the product left is no longer listed
        # Another filter (e.g. a search) does not hide the vendor's other categories
        filtered = self.env['product.product'].search_panel_select_range(
            'mariwan_stock_group_id', enable_counters=True, expand=True,
            search_domain=[('is_storable', '=', True), ('id', '=', self.product.id)])
        self.assertIn(product.mariwan_stock_group_id.id, [v['id'] for v in filtered['values']])
        product.action_archive()
        panel = self.env['product.product'].search_panel_select_range(
            'mariwan_stock_group_id', enable_counters=True, expand=True, search_domain=[('is_storable', '=', True)])
        self.assertEqual([v['id'] for v in panel['values'] if v.get('parent_id') == root.id], [])
        self.assertIn(root.id, [v['id'] for v in panel['values']])

    def test_credit_limit_block(self):
        form = self._form(self.credit_customer, 6)  # 6 x 230 = 1380 > 1000
        form.action_check_availability()
        form.action_create_quotation()
        with self.assertRaises(UserError):
            form.action_confirm_order()
        order = form.sale_order_ids
        order.action_mariwan_override_credit()
        form.action_confirm_order()
        self.assertEqual(order.state, 'sale')
        # R6: the confirmed order is not invoiced yet but still counts against the limit
        small = self._form(self.credit_customer, 1)  # 230 alone is within 1000
        small.action_check_availability()
        small.action_create_quotation()
        with self.assertRaises(UserError):
            small.action_confirm_order()
        order.picking_ids.button_validate()  # credit: released on confirmation

    # 16.4 -------------------------------------------------------------------
    def test_import_flow_with_landed_cost(self):
        form = self._form(self.cash_customer, 15, fulfilment_type='import')
        line = form.line_ids
        self.assertEqual(line.vendor_id, self.vendor)
        self.assertEqual(line.landed_cost_unit, 20.0)  # 10% estimate on 200
        form.action_reserve_all()
        self.assertEqual(line.reserved_qty, 10)
        form.action_create_purchase_order()
        po = form.purchase_order_ids
        self.assertEqual(po.state, 'draft', "Nothing is ordered automatically")
        self.assertEqual(po.order_line.product_qty, 5)
        self.assertEqual(form.state, 'awaiting_stock')
        po.button_confirm()
        if po.state == 'to approve':
            po.button_approve()
        receipt = po.picking_ids
        receipt.button_validate()
        self.assertEqual(line.reserved_qty, 15, "Received stock is assigned to the waiting customer first")

        freight = self.env.ref('mariwan_config.product_lc_freight')
        landed = self.env['stock.landed.cost'].create({
            'picking_ids': [Command.set(receipt.ids)],
            'cost_lines': [Command.create({
                'product_id': freight.id, 'name': 'Freight', 'price_unit': 150.0,
                'split_method': 'equal', 'account_id': self.env.ref('mariwan_config.account_landed_cost_clearing').id,
            })],
        })
        landed.compute_landed_cost()
        landed.button_validate()
        self.assertTrue(line.landed_cost_is_actual)
        self.assertEqual(line.actual_landed_cost_unit, 30.0)
        self.assertEqual(line.total_unit_cost, 230.0)
        self.assertAlmostEqual(line.price_unit, 264.5)
        move_accounts = landed.account_move_id.line_ids.account_id
        self.assertIn(self.env.ref('mariwan_config.account_landed_cost_clearing'), move_accounts)

    # 16.5 -------------------------------------------------------------------
    def test_dropship_flow(self):
        form = self._form(self.credit_customer, 2, self.dropship_product, dropship_extra_cost=20.0)
        line = form.line_ids
        self.assertEqual(line.fulfilment_type, 'dropship')
        self.assertEqual(line.availability_status, 'na')
        self.assertEqual(line.total_unit_cost, 190.0)
        self.assertAlmostEqual(line.price_unit, 218.5)
        form.action_check_availability()
        form.action_create_quotation()
        form.action_confirm_order()
        po = self.env['purchase.order'].search([('mariwan_order_form_id', '=', form.id)])
        self.assertEqual(po.state, 'draft', "Standard drop-ship RFQ waits for review")
        self.assertEqual(po.mariwan_delivery_type, 'dropship')
        self.assertEqual(po.dest_address_id, form.partner_shipping_id)
        po.button_confirm()
        if po.state == 'to approve':
            po.button_approve()
        shipment = po.picking_ids
        self.assertEqual(shipment.picking_type_code, 'dropship')
        shipment.write({'carrier_tracking_ref': 'TRK1', 'mariwan_dispatch_date': fields.Date.today()})
        form._update_progress()
        self.assertEqual(form.state, 'in_delivery')
        self.assertEqual(line.line_status, 'dispatched')
        shipment.button_validate()
        self.assertEqual(form.state, 'delivered')
        self.assertFalse(self.dropship_product.with_context(warehouse_id=self.warehouse.id).qty_available,
                         "Drop-ship goods never enter stock")

    def test_mixed_order_type(self):
        form = self._form(self.cash_customer, 1)
        form.write({'line_ids': [Command.create({'product_id': self.dropship_product.id, 'product_qty': 1})]})
        self.assertEqual(form.order_type, 'mixed')

    def test_fixed_pricelist_price(self):
        """Client price list: fixed UAE price per item wins over the markup rule."""
        self.env['product.pricelist.item'].create({
            'pricelist_id': self.pricelist.id,
            'applied_on': '0_product_variant',
            'product_id': self.product.id,
            'compute_price': 'fixed',
            'fixed_price': 280.0,
        })
        line = self._form(self.cash_customer, 2).line_ids
        self.assertEqual(line.price_unit, 280.0)
        self.assertAlmostEqual(line.margin_percent, 40.0)
        self.assertEqual(line.margin_amount, 160.0)

    def test_product_market_prices_match_quotation(self):
        """UAE / GCC Price on the product = the price on the Order Form and its quotation."""
        template = self.product.product_tmpl_id
        template.write({'mariwan_uae_price': 310.0, 'mariwan_gcc_price': 290.0})
        gcc_customer = self.env['res.partner'].create({
            'name': 'GCC Customer', 'is_company': True, 'mariwan_customer_type': 'cash',
            'property_product_pricelist': self.env.ref('mariwan_config.pricelist_gcc').id})
        for partner, price in ((self.cash_customer, 310.0), (gcc_customer, 290.0)):
            form = self._form(partner, 1)
            self.assertEqual(form.pricelist_id, partner.property_product_pricelist)
            self.assertEqual(form.line_ids.price_unit, price)
            form.action_check_availability()
            form.action_create_quotation()
            self.assertEqual(form.sale_order_ids.order_line.price_unit, price)
        template.mariwan_gcc_price = 0.0  # removes the fixed GCC price
        template.invalidate_recordset(['mariwan_gcc_price'])
        self.assertEqual(template.mariwan_gcc_price, 0.0)
        officer = self.env['res.users'].create({
            'name': 'Officer', 'login': 'officer_price_test',
            'group_ids': [Command.set(self.env.ref('mariwan_order_form.group_officer').ids)],
        })
        with self.assertRaises(UserError):
            template.with_user(officer).mariwan_uae_price = 1.0
