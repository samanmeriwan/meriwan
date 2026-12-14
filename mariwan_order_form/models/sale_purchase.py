from odoo import api, fields, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    mariwan_order_form_id = fields.Many2one('mariwan.order.form', 'Order Form', copy=False, index='btree_not_null',
                                            readonly=True)
    mariwan_payment_type = fields.Selection([('cash', 'Cash'), ('credit', 'Credit')], 'Payment Type',
                                            compute='_compute_mariwan_payment_type', store=True, readonly=False)
    mariwan_credit_override = fields.Boolean('Credit Block Overridden', copy=False, readonly=True, tracking=True)
    # sudo: salespeople see the payment status without access to the invoices
    mariwan_amount_paid = fields.Monetary('Amount Paid', compute='_compute_mariwan_payment', compute_sudo=True)
    mariwan_delivery_released = fields.Boolean('Delivery Released', compute='_compute_mariwan_payment',
                                               compute_sudo=True)
    mariwan_payment_status = fields.Selection(
        [('not_paid', 'Not Paid'), ('partial', 'Partially Paid'), ('paid', 'Paid')], 'Payment Status',
        compute='_compute_mariwan_payment', compute_sudo=True,
        help="Payments applied to the invoices of this order, compared with the order total.")
    mariwan_payment_count = fields.Integer(compute='_compute_mariwan_payment_count', compute_sudo=True)

    @api.depends('partner_id')
    def _compute_mariwan_payment_type(self):
        for order in self:
            if order.mariwan_order_form_id:
                order.mariwan_payment_type = order.mariwan_order_form_id.payment_type
            else:
                order.mariwan_payment_type = order.partner_id.commercial_partner_id.mariwan_customer_type or 'cash'

    def _mariwan_required_payment(self):
        self.ensure_one()
        if self.company_id.mariwan_cash_release_rule == 'advance':
            return self.currency_id.round(self.amount_total * self.company_id.mariwan_cash_advance_percent / 100.0)
        return self.amount_total

    def _mariwan_paid_on_invoice(self, invoice):
        """Amount paid on the invoice for this order: an invoice of several orders is shared between them."""
        self.ensure_one()
        # Payments without journal entry (journals without outstanding account) do not reduce the residual.
        pending = sum(invoice.matched_payment_ids.filtered(
            lambda p: not p.move_id and p.state in ('paid', 'reconciled')).mapped('amount'))
        paid = invoice.amount_total - invoice.amount_residual + min(pending, invoice.amount_residual)
        lines = invoice.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
        own_lines = lines.filtered(lambda l: self in l.sale_line_ids.order_id)
        total = sum(lines.mapped('price_total'))
        if own_lines != lines and total:
            paid = self.currency_id.round(paid * sum(own_lines.mapped('price_total')) / total)
        return -paid if invoice.move_type == 'out_refund' else paid

    @api.depends('invoice_ids.payment_state', 'invoice_ids.amount_residual', 'amount_total')
    def _compute_mariwan_payment(self):
        for order in self:
            paid = sum(order._mariwan_paid_on_invoice(invoice)
                       for invoice in order.invoice_ids if invoice.state == 'posted')
            order.mariwan_amount_paid = paid
            order.mariwan_delivery_released = order.mariwan_payment_type != 'cash' or \
                order.currency_id.compare_amounts(paid, order._mariwan_required_payment()) >= 0
            if order.currency_id.compare_amounts(paid, 0.0) <= 0:
                order.mariwan_payment_status = 'not_paid'
            elif order.currency_id.compare_amounts(paid, order.amount_total) < 0:
                order.mariwan_payment_status = 'partial'
            else:
                order.mariwan_payment_status = 'paid'

    def _mariwan_payments(self):
        """Payments of the invoices of the order (the standard button only counts online transactions)."""
        return self.invoice_ids.reconciled_payment_ids.filtered(lambda p: p.state not in ('canceled', 'rejected'))

    @api.depends('invoice_ids.reconciled_payment_ids.state')
    def _compute_mariwan_payment_count(self):
        for order in self:
            order.mariwan_payment_count = len(order._mariwan_payments())

    def action_mariwan_view_payments(self):
        return self._mariwan_payments()._get_records_action(
            name=self.env._("Payments"), context={'create': False})

    # ------------------------------------------------------------------
    # Credit control (tasks 2.7 / 6.4, rule R6): standard credit limit, made blocking
    # ------------------------------------------------------------------
    def _mariwan_credit_issue(self):
        self.ensure_one()
        partner = self.partner_id.commercial_partner_id.sudo()
        if self.mariwan_payment_type != 'credit' or self.mariwan_credit_override:
            return False
        today = fields.Date.context_today(self)
        overdue = sum(self.env['account.move.line'].sudo().search([
            ('partner_id', 'child_of', partner.id),
            ('account_type', '=', 'asset_receivable'),
            ('parent_state', '=', 'posted'),
            ('reconciled', '=', False),
            ('date_maturity', '<', today),
            ('company_id', '=', self.company_id.id),
        ]).mapped('amount_residual'))
        if overdue > 0:
            return self.env._("the customer has overdue invoices (%s)", self.currency_id.format(overdue))
        partner = partner.with_company(self.company_id)
        limit = partner.credit_limit
        # Same exposure as Odoo's own credit warning: open invoices + confirmed orders not yet invoiced.
        balance = partner.credit + partner.credit_to_invoice
        if limit and balance + self.amount_total > limit:
            return self.env._("the credit limit %(limit)s would be exceeded (balance %(balance)s including "
                              "orders not yet invoiced + order %(order)s)",
                              limit=self.currency_id.format(limit), balance=self.currency_id.format(balance),
                              order=self.currency_id.format(self.amount_total))
        return False

    def action_confirm(self):
        for order in self:
            issue = order._mariwan_credit_issue()
            if issue:
                raise UserError(self.env._(
                    "Cannot confirm %(order)s: %(issue)s. A Finance Manager can override the credit block.",
                    order=order.name, issue=issue))
        res = super().action_confirm()
        for order in self.filtered('mariwan_order_form_id'):
            form = order.mariwan_order_form_id
            # The Order Form hold becomes the standard delivery reservation (flow B4).
            form.reservation_ids.filtered(lambda r: r.state == 'active').write({'state': 'converted'})
            if form.state not in ('cancel', 'closed'):
                form.state = 'confirmed'
            form._log(self.env._("Sales order %s confirmed.", order._get_html_link()))
        return res

    def action_mariwan_override_credit(self):
        if not self.env.user.has_group('mariwan_order_form.group_finance_manager'):
            raise UserError(self.env._("Only the Finance Manager can override the credit block."))
        for order in self.sudo():
            order.mariwan_credit_override = True
            order.message_post(body=self.env._("Credit block overridden by %s.", self.env.user.name),
                               author_id=self.env.user.partner_id.id)
        return True

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        vals['mariwan_order_form_id'] = self.mariwan_order_form_id.id
        return vals

    # ------------------------------------------------------------------
    # Client request: invoicing takes the goods out of stock. The invoiced quantity is
    # delivered from the open delivery order (validated with a backorder for the rest).
    # Cash customers keep rule R5: their delivery is validated once the payment is in.
    # ------------------------------------------------------------------
    def _mariwan_deliver_invoiced(self, report_short=True):
        for order in self.sudo():
            if not order.company_id.mariwan_deliver_on_invoice or order.state != 'sale' \
                    or not order.mariwan_delivery_released:
                continue
            todo = {}
            for line in order.order_line.filtered(lambda l: l.product_id.is_storable):
                qty = line.product_uom_id._compute_quantity(line.qty_invoiced - line.qty_delivered,
                                                            line.product_id.uom_id)
                if line.product_id.uom_id.compare(qty, 0) > 0:
                    todo[line] = qty
            if not todo:
                continue
            pickings = order.picking_ids.filtered(
                lambda p: p.picking_type_code == 'outgoing' and p.state not in ('draft', 'done', 'cancel')
                and p.location_id.usage == 'internal')
            if not pickings:
                continue
            pickings.move_ids.filtered(
                lambda m: m.state in ('confirmed', 'partially_available', 'waiting'))._action_assign()
            plan = {}
            for move in pickings.move_ids.filtered(lambda m: m.state not in ('done', 'cancel') and m.sale_line_id in todo):
                uom = move.product_id.uom_id
                qty = min(todo[move.sale_line_id], move.quantity_product_uom)
                if uom.compare(qty, 0) > 0:
                    plan[move] = qty
                    todo[move.sale_line_id] -= qty
            to_validate = self.env['stock.move'].concat(*plan).picking_id
            for move in to_validate.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                if move in plan:
                    move.quantity = move.product_id.uom_id._compute_quantity(plan[move], move.uom_id)
                    move.picked = True
                else:
                    move.picked = False  # not invoiced yet: stays on the backorder
            short = [(line, qty) for line, qty in todo.items() if line.product_id.uom_id.compare(qty, 0) > 0]
            for picking in to_validate:
                try:
                    with self.env.cr.savepoint():
                        res = picking.with_context(skip_backorder=True, skip_sms=True).button_validate()
                        if isinstance(res, dict):
                            raise UserError(self.env._("an extra step is needed (%s)", res.get('name') or ''))
                    order.message_post(body=self.env._(
                        "Invoiced quantities delivered from stock: %s.", picking._get_html_link()))
                except UserError as error:
                    order.message_post(body=self.env._(
                        "Could not deliver %(picking)s automatically after invoicing: %(error)s. "
                        "Validate it from the delivery order.", picking=picking._get_html_link(), error=error))
            if short and report_short:
                order.message_post(body=self.env._(
                    "Invoiced but not in stock, still to deliver: %s.",
                    ', '.join(f"{line.product_id.display_name} ({line.product_id.uom_id.round(qty):g})"
                              for line, qty in short)))


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    mariwan_line_id = fields.Many2one('mariwan.order.form.line', 'Order Form Line', copy=False,
                                      index='btree_not_null')
    mariwan_delivery_date = fields.Date(related='mariwan_line_id.delivery_date', string='Tentative Delivery')
    mariwan_reservation_status = fields.Selection(related='mariwan_line_id.reservation_status',
                                                  string='Reservation')


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    mariwan_order_form_id = fields.Many2one('mariwan.order.form', 'Order Form', copy=False,
                                            index='btree_not_null', compute='_compute_mariwan_order_form_id',
                                            store=True, readonly=False)
    mariwan_delivery_type = fields.Selection([('warehouse', 'Warehouse'), ('dropship', 'Drop Ship to Customer')],
                                             'Delivery Type', compute='_compute_mariwan_delivery_type', store=True)
    # Task 7.2: import shipment details
    mariwan_container_no = fields.Char('Container / Shipment No.')
    mariwan_port_of_loading = fields.Char('Port of Loading')
    mariwan_eta = fields.Date('ETA')
    mariwan_shipping_company = fields.Char('Shipping Company')
    mariwan_bl_number = fields.Char('Bill of Lading No.')

    @api.depends('order_line.mariwan_line_id', 'order_line.sale_line_id')
    def _compute_mariwan_order_form_id(self):
        for po in self:
            form = po.order_line.mariwan_line_id.order_form_id[:1] \
                or po.order_line.sale_line_id.order_id.mariwan_order_form_id[:1]
            po.mariwan_order_form_id = form or po.mariwan_order_form_id

    @api.depends('picking_type_id.code')
    def _compute_mariwan_delivery_type(self):
        for po in self:
            po.mariwan_delivery_type = 'dropship' if po.picking_type_id.code == 'dropship' else 'warehouse'

    def button_confirm(self):
        # Flow D4: drop-ship order is placed after payment for cash customers.
        for po in self.filtered(lambda p: p.mariwan_delivery_type == 'dropship'):
            for order in po.order_line.sale_line_id.order_id:
                if not order.mariwan_delivery_released:
                    raise UserError(self.env._(
                        "%(po)s: %(so)s is a cash sale; register the customer payment before placing "
                        "the drop-ship order.", po=po.name, so=order.name))
        res = super().button_confirm()
        # Task 7.4: notify the approver when the PO waits for approval.
        approvers = self.env.ref('purchase.group_purchase_manager').all_user_ids.filtered(lambda u: not u.share)
        for po in self.filtered(lambda p: p.state == 'to approve'):
            for user in approvers.filtered(lambda u: po.company_id in u.company_ids)[:3]:
                po.activity_schedule('mail.mail_activity_data_todo', user_id=user.id,
                                     summary=self.env._("Purchase order to approve"))
        self.sudo().mariwan_order_form_id._update_state_from_lines()
        return res

    def button_approve(self, force=False):
        res = super().button_approve(force=force)
        self.activity_ids.filtered(lambda a: a.summary == self.env._("Purchase order to approve")).action_done()
        return res


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    mariwan_line_id = fields.Many2one('mariwan.order.form.line', 'Order Form Line', copy=False,
                                      index='btree_not_null', compute='_compute_mariwan_line_id', store=True,
                                      readonly=False)

    @api.depends('sale_line_id.mariwan_line_id')
    def _compute_mariwan_line_id(self):
        for line in self:
            line.mariwan_line_id = line.sale_line_id.mariwan_line_id or line.mariwan_line_id


class AccountMove(models.Model):
    _inherit = 'account.move'

    # Copied on reversal so credit notes keep the Order Form link (task 10.6).
    mariwan_order_form_id = fields.Many2one('mariwan.order.form', 'Order Form', index='btree_not_null')
