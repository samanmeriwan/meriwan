from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .mariwan_order_form_line import FULFILMENT_TYPES

# Tasks 4.1 - 4.3. HS code, country of origin, weight, volume, vendors (seller_ids),
# vendor currency, credit limit, payment terms, addresses and bank accounts are
# standard Odoo fields; only what Odoo does not have is added here.


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    mariwan_brand = fields.Char('Brand')
    mariwan_model = fields.Char('Model')
    mariwan_fulfilment_type = fields.Selection(
        FULFILMENT_TYPES, 'Default Fulfilment Type', default='stock', required=True,
        help="Default fulfilment type on Order Form lines.")
    mariwan_min_stock = fields.Float(
        'Minimum Stock (alert)', digits='Product Unit',
        help="Alert / dashboard only - never creates a purchase order.")
    mariwan_below_min = fields.Boolean('Below Minimum Stock', compute='_compute_mariwan_below_min',
                                       search='_search_mariwan_below_min')
    mariwan_out_of_stock = fields.Boolean('Out of Stock', compute='_compute_mariwan_out_of_stock',
                                          search='_search_mariwan_out_of_stock',
                                          help="Had stock before and has none left now.")
    # Task 9.1: the client's per-item market prices, kept in the UAE / GCC Market price lists
    # (the price the Order Form and quotation use), shown and edited on the product.
    mariwan_uae_price = fields.Float(
        'UAE Price', digits='Product Price', compute='_compute_mariwan_market_prices',
        inverse='_inverse_mariwan_uae_price', help="Fixed price in the UAE Market price list (UAE customers).")
    mariwan_gcc_price = fields.Float(
        'GCC Price', digits='Product Price', compute='_compute_mariwan_market_prices',
        inverse='_inverse_mariwan_gcc_price', help="Fixed price in the GCC Market price list (GCC customers).")

    def _mariwan_market_item(self, xmlid):
        pricelist = self.env.ref(f'mariwan_config.{xmlid}', raise_if_not_found=False)
        if not pricelist or not self.id:
            return pricelist, self.env['product.pricelist.item']
        return pricelist, self.env['product.pricelist.item'].sudo().search([
            ('pricelist_id', '=', pricelist.id), ('applied_on', '=', '1_product'),
            ('product_tmpl_id', '=', self.id), ('compute_price', '=', 'fixed')], limit=1)

    def _compute_mariwan_market_prices(self):
        for product in self:
            product.mariwan_uae_price = product._mariwan_market_item('pricelist_uae')[1].fixed_price
            product.mariwan_gcc_price = product._mariwan_market_item('pricelist_gcc')[1].fixed_price

    def _inverse_mariwan_uae_price(self):
        self._mariwan_set_market_price('pricelist_uae', 'mariwan_uae_price')

    def _inverse_mariwan_gcc_price(self):
        self._mariwan_set_market_price('pricelist_gcc', 'mariwan_gcc_price')

    def _mariwan_set_market_price(self, xmlid, fname):
        if not self.env.su and not self.env.user.has_group('mariwan_order_form.group_pricing_manager'):
            raise UserError(self.env._("Only the Pricing Manager can change the UAE / GCC prices."))
        for product in self:
            pricelist, item = product._mariwan_market_item(xmlid)
            price = product[fname]
            if not pricelist:
                continue
            if item and price:
                item.fixed_price = price
            elif item:
                item.unlink()  # no price: the price list falls back to its default rule
            elif price:
                item.create({'pricelist_id': pricelist.id, 'applied_on': '1_product', 'product_tmpl_id': product.id,
                             'compute_price': 'fixed', 'fixed_price': price})

    def _get_related_fields_variant_template(self):
        # HS code / origin are stored on the variant: also keep them when a product is created
        # (form or import), when the variant does not exist yet.
        return super()._get_related_fields_variant_template() + ['hs_code', 'country_of_origin']

    def _compute_mariwan_below_min(self):
        for product in self:
            product.mariwan_below_min = bool(product.mariwan_min_stock) and product.qty_available < product.mariwan_min_stock

    def _search_mariwan_below_min(self, operator, value):
        if operator != 'in':
            return NotImplemented
        products = self.search([('mariwan_min_stock', '>', 0)]).filtered(lambda p: p.mariwan_below_min)
        return [('id', 'in' if True in value else 'not in', products.ids)]


    # ------------------------------------------------------------------
    # Client request: a part number that runs out (stock 0 after a movement) is highlighted
    # and the Inventory managers get a To-Do; it is closed when the part is back in stock.
    # Parts that never had stock are not "out of stock" (1000+ catalogue items).
    # ------------------------------------------------------------------
    def _compute_mariwan_out_of_stock(self):
        groups = self.env['stock.move']._read_group(
            [('product_id.product_tmpl_id', 'in', self.ids), ('state', '=', 'done')],
            ['product_id']) if self.ids else []
        moved = {variant.product_tmpl_id for (variant,) in groups}
        for product in self:
            product.mariwan_out_of_stock = product.is_storable and product in moved \
                and product.uom_id.compare(product.qty_available, 0) <= 0

    def _search_mariwan_out_of_stock(self, operator, value):
        if operator != 'in':
            return NotImplemented
        domain = [('is_storable', '=', True), ('qty_available', '<=', 0),
                  ('product_variant_ids.stock_move_ids.state', '=', 'done')]
        ids = self.with_context(active_test=False)._search(domain)
        return [('id', 'in' if True in value else 'not in', ids)]

    def _mariwan_check_out_of_stock(self):
        summary = self.env._("Out of stock")
        managers = self.env.ref('stock.group_stock_manager').sudo().all_user_ids.filtered(
            lambda u: not u.share and u.active and u.id != self.env.ref('base.user_root').id)
        for product in self.sudo():
            users = managers.filtered(lambda u: not product.company_id or product.company_id in u.company_ids)
            open_alerts = product.activity_ids.filtered(lambda a: a.summary == summary)
            if product.uom_id.compare(product.qty_available, 0) <= 0:
                for user in users - open_alerts.user_id:
                    product.activity_schedule(
                        'mail.mail_activity_data_todo', summary=summary, user_id=user.id,
                        note=self.env._("%s has no stock left. Reorder or update the customers waiting for it.",
                                        product.display_name))
            elif open_alerts:
                open_alerts.action_feedback(feedback=self.env._(
                    "Back in stock: %s", product.uom_id.round(product.qty_available)))

    # Product import: one sheet for new and existing products, plus the stock on hand.
    mariwan_import_qty = fields.Float(
        'Stock Quantity', digits='Product Unit', compute='_compute_mariwan_import_qty',
        inverse='_inverse_mariwan_import_qty',
        help="Import only: sets the quantity on hand in the main warehouse (WH/Stock).")

    def _compute_mariwan_import_qty(self):
        for product in self:
            product.mariwan_import_qty = product.qty_available

    def _inverse_mariwan_import_qty(self):
        # The value is applied by load(); editing it elsewhere does nothing.
        pass

    @api.model
    def load(self, fields, data):
        """Product import by Internal Reference:
        - a part number that already exists is not created again: only the cells filled in
          for it are written, empty cells keep the current value (no wiped prices);
        - a new part number creates the product;
        - an optional 'Stock Quantity' column sets the quantity on hand."""
        if not self.env.context.get('import_file') or 'default_code' not in fields \
                or {'id', '.id'} & set(fields):
            return super().load(fields, data)
        code_col = fields.index('default_code')
        qty_col = fields.index('mariwan_import_qty') if 'mariwan_import_qty' in fields else None

        # Split the rows into records: a row with a part number starts a record,
        # the rows below it without one (extra vendor lines) belong to it.
        spans = []
        for index, row in enumerate(data):
            if (row[code_col] or '').strip() or not spans:
                spans.append([index, index + 1])
            else:
                spans[-1][1] = index + 1
        codes = [(data[start][code_col] or '').strip() for start, _end in spans]
        existing = {p.default_code: p.id for p in self.search([('default_code', 'in', [c for c in codes if c])])}

        keep = [i for i, f in enumerate(fields) if f != 'mariwan_import_qty']
        ids, messages = [], []

        def run(cols, rows, dbid=None, offset=0):
            names = [fields[i] for i in cols]
            if dbid:
                names.append('.id')
                rows = [row + [str(dbid) if n == 0 else ''] for n, row in enumerate(rows)]
            result = super(ProductTemplate, self).load(names, rows)
            for message in result.get('messages', []):
                message = dict(message)
                if offset and 'rows' in message:
                    message['rows'] = {k: v + offset for k, v in message['rows'].items()}
                messages.append(message)
            ids.extend(result.get('ids') or [])

        new_rows, new_starts = [], []
        for (start, end), code in zip(spans, codes):
            rows = data[start:end]
            if code in existing:
                # Already in Odoo: not created again. Only the cells filled in for it are
                # written (prices, name...); empty cells keep the current value.
                cols = [i for i in keep if i != code_col and any((r[i] or '').strip() for r in rows)]
                if cols:
                    run(cols, [[r[i] for i in cols] for r in rows], dbid=existing[code], offset=start)
                else:
                    ids.append(existing[code])
            else:
                new_starts.append(start)
                new_rows.extend(rows)
        if new_rows:
            # Row numbers of errors in new products: map back to the file rows.
            before = len(messages)
            run(keep, [[r[i] for i in keep] for r in new_rows])
            if new_starts and len(new_starts) == len(new_rows):
                for message in messages[before:]:
                    if 'rows' in message and message['rows']['from'] < len(new_starts):
                        message['rows'] = {k: new_starts[min(v, len(new_starts) - 1)]
                                           for k, v in message['rows'].items()}

        if qty_col is not None and not any(m.get('type') == 'error' for m in messages):
            for (start, _end), code in zip(spans, codes):
                value = (data[start][qty_col] or '').strip()
                if not code or not value:
                    continue
                product = self.search([('default_code', '=', code)], limit=1)
                error = product._mariwan_set_stock_quantity(value)
                if error:
                    messages.append({'type': 'error', 'rows': {'from': start, 'to': start},
                                     'record': start, 'field': 'mariwan_import_qty', 'message': error})
        if any(m.get('type') == 'error' for m in messages):
            ids = False
        return {'ids': ids, 'messages': messages, 'nextrow': 0}

    def _mariwan_set_stock_quantity(self, value):
        """Set the quantity on hand in the main warehouse; returns an error message or None."""
        self.ensure_one()
        try:
            qty = float(value)
        except ValueError:
            return self.env._("Stock Quantity '%s' is not a number.", value)
        if qty < 0:
            return self.env._("Stock Quantity cannot be negative.")
        if not self.is_storable:
            return self.env._("%s does not track inventory, so it cannot have a stock quantity.", self.default_code)
        company = self.company_id or self.env.company
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        if not warehouse:
            return self.env._("No warehouse found for %s.", company.name)
        quant = self.env['stock.quant'].with_context(inventory_mode=True).create({
            'product_id': self.product_variant_id.id,
            'location_id': warehouse.lot_stock_id.id,
            'inventory_quantity': qty,
        })
        quant.action_apply_inventory()
        return None


class ProductProduct(models.Model):
    _inherit = 'product.product'

    @api.constrains('default_code', 'company_id', 'active')
    def _check_mariwan_unique_default_code(self):
        """A part number may exist only once, so re-importing a product file
        fails with a clear message instead of creating duplicate products."""
        for product in self.filtered(lambda p: p.active and p.default_code):
            domain = [('id', '!=', product.id), ('default_code', '=', product.default_code)]
            if product.company_id:
                domain += [('company_id', 'in', [False, product.company_id.id])]
            other = self.sudo().search(domain, limit=1)
            if other:
                raise ValidationError(self.env._(
                    "Internal Reference %(code)s already exists (%(product)s). "
                    "To update existing products, export them first and import with the ID column, "
                    "or edit the product directly.",
                    code=product.default_code, product=other.display_name))


class ProductCategory(models.Model):
    _inherit = 'product.category'

    mariwan_landed_cost_estimate = fields.Float(
        'Estimated Landed Cost %', digits=(16, 2),
        help="Task 8.5: estimated landed cost (% of vendor cost) used on Order Form import lines "
             "until the actual landed cost is validated. Maintained by the Pricing Manager.")


class ResPartner(models.Model):
    _inherit = 'res.partner'

    mariwan_customer_type = fields.Selection([('cash', 'Cash'), ('credit', 'Credit')], 'Customer Type',
                                             default='cash')
    mariwan_region = fields.Selection([
        ('abu_dhabi', 'Abu Dhabi'), ('dubai', 'Dubai'), ('sharjah', 'Sharjah'), ('ajman', 'Ajman'),
        ('umm_al_quwain', 'Umm Al Quwain'), ('ras_al_khaimah', 'Ras Al Khaimah'), ('fujairah', 'Fujairah'),
        ('gcc', 'GCC'), ('other', 'Other'),
    ], 'Sales Region')
    mariwan_vendor_type = fields.Selection([
        ('overseas', 'Overseas Supplier'), ('local', 'Local Supplier'), ('dropship', 'Drop-Ship Vendor'),
    ], 'Vendor Type')
    mariwan_trade_licence = fields.Char('Trade Licence No.')
    mariwan_dispatch_contact_id = fields.Many2one(
        'res.partner', 'Dispatch Contact', domain="[('parent_id', '=', id)]",
        help="Drop-ship vendors: the contact who receives the delivery instructions.")


class ResCompany(models.Model):
    _inherit = 'res.company'

    mariwan_reservation_grace_days = fields.Integer('Reservation Grace Period (days)', default=3)
    mariwan_cash_release_rule = fields.Selection([
        ('full', 'Full payment'), ('advance', 'Advance received'),
    ], 'Cash Sale Delivery Release', default='full', required=True)
    mariwan_cash_advance_percent = fields.Float('Required Advance %', default=50.0)
    mariwan_deliver_on_invoice = fields.Boolean(
        'Deliver Stock on Invoice', default=True,
        help="Posting a customer invoice validates its delivery order for the invoiced quantities "
             "(cash sales: once the payment releases the delivery).")


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    mariwan_reservation_grace_days = fields.Integer(related='company_id.mariwan_reservation_grace_days',
                                                    readonly=False)
    mariwan_cash_release_rule = fields.Selection(related='company_id.mariwan_cash_release_rule', readonly=False)
    mariwan_cash_advance_percent = fields.Float(related='company_id.mariwan_cash_advance_percent', readonly=False)
    mariwan_deliver_on_invoice = fields.Boolean(related='company_id.mariwan_deliver_on_invoice', readonly=False)
