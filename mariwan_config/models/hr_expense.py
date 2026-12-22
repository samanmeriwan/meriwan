from odoo import fields, models


class HrExpense(models.Model):
    _inherit = 'hr.expense'

    # Client: "Paid by" should offer the company bank / cash, not a company card.
    # The bank / cash journal is then chosen in Payment Method.
    payment_mode = fields.Selection(
        selection=[
            ('own_account', "Employee"),
            ('company_account', "Company (Bank / Cash)"),
        ],
    )

    def _create_move(self):
        """Client: an expense paid from the bank / cash must show on that account at once.
        Odoo leaves the company-paid payment in draft; post it when the expense is approved."""
        res = super()._create_move()
        moves = self.filtered(lambda e: e.payment_mode == 'company_account').account_move_id.sudo()
        payments = moves.origin_payment_id.filtered(lambda p: p.state == 'draft')
        if payments:
            payments.action_post()
        moves.filtered(lambda m: m.state == 'draft').action_post()
        return res
