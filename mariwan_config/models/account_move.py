from odoo import api, fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    # Client: attach the receipt directly on the journal entry form.
    mariwan_receipt_ids = fields.Many2many(
        'ir.attachment', 'account_move_mariwan_receipt_rel', 'move_id', 'attachment_id',
        string="Receipt", copy=False,
        help="Receipt / supporting document of this entry. Also listed in the entry's attachments.")

    def _mariwan_link_receipts(self):
        # Uploaded before the entry was saved: link the file to the entry so it also shows in the chatter.
        for move in self:
            move.mariwan_receipt_ids.filtered(lambda a: not a.res_id).sudo().write(
                {'res_model': 'account.move', 'res_id': move.id})

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        moves.filtered('mariwan_receipt_ids')._mariwan_link_receipts()
        return moves

    def write(self, vals):
        res = super().write(vals)
        if 'mariwan_receipt_ids' in vals:
            self._mariwan_link_receipts()
        return res
