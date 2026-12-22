from odoo import api, models


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    @api.model
    def get_account_dashboard_kpis(self):
        cards = super().get_account_dashboard_kpis()
        action = self.env.ref('mariwan_config.action_dashboard_expenses', raise_if_not_found=False)
        for card in cards:
            if action and card.get('id') == 'expenses':
                card['action_id'] = action.id
        return cards
