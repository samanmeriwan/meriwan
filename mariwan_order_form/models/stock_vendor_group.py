from odoo import api, fields, models


class MariwanStockGroup(models.Model):
    """Vendor > Category tree for the left panel of Inventory > Reporting > Stock (client request: each vendor
    separately with its categories). Filled automatically from the product's vendor and category."""
    _name = 'mariwan.stock.group'
    _description = 'Stock Report Vendor / Category'
    _parent_store = True
    _order = 'sequence, name'

    sequence = fields.Integer(default=10, help="Vendors keep the order they were added in; categories are alphabetical.")
    name = fields.Char(compute='_compute_name', store=True)
    parent_id = fields.Many2one('mariwan.stock.group', index=True, ondelete='cascade')
    parent_path = fields.Char(index=True)
    partner_id = fields.Many2one('res.partner', 'Vendor', required=True, ondelete='cascade', index=True)
    categ_id = fields.Many2one('product.category', 'Category', ondelete='cascade')
    active = fields.Boolean(compute='_compute_active', store=True)

    _vendor_category_unique = models.Constraint('UNIQUE NULLS NOT DISTINCT (partner_id, categ_id)',
                                                'Each vendor / category exists once.')

    @api.depends('partner_id.name', 'categ_id.name')
    def _compute_name(self):
        for group in self:
            group.name = group.categ_id.name if group.categ_id else (group.partner_id.name or '').upper()

    @api.depends('partner_id.mariwan_stock_section')
    def _compute_active(self):
        for group in self:
            group.active = group.partner_id.mariwan_stock_section

    @api.model
    def _mariwan_node(self, partner, categ):
        """The group of a vendor (categ empty) or of a vendor's category; created when missing."""
        groups = self.sudo().with_context(active_test=False)
        node = groups.search([('partner_id', '=', partner.id), ('categ_id', '=', categ.id)], limit=1)
        if not node:
            parent = groups._mariwan_node(partner, self.env['product.category']) if categ else groups
            node = groups.create({'partner_id': partner.id, 'categ_id': categ.id, 'parent_id': parent.id})
            if not categ:
                node.sequence = node.id
        return node

    @api.model
    def _mariwan_sync(self):
        """Vendors with their own section are shown even without products (e.g. ABRO before its items arrive)."""
        for partner in self.env['res.partner'].sudo().search([('mariwan_stock_section', '=', True)]):
            self._mariwan_node(partner, self.env['product.category'])
        self.env['product.template'].sudo().with_context(active_test=False).search(
            [('is_storable', '=', True)])._compute_mariwan_stock_group_id()


class ResPartner(models.Model):
    _inherit = 'res.partner'

    mariwan_stock_section = fields.Boolean(
        'Own Section in Stock Report',
        help="Inventory > Reporting > Stock lists this vendor separately, with the categories of its products.")

    def write(self, vals):
        res = super().write(vals)
        if vals.get('mariwan_stock_section'):
            self.env['mariwan.stock.group']._mariwan_sync()
        return res

    @api.model
    def _mariwan_setup_stock_sections(self, names):
        """Data: the client's two vendors (Power Stop, ABRO) get their section, when they exist."""
        for name in names:
            self.sudo().search([('name', '=ilike', name), ('supplier_rank', '>', 0)]).write(
                {'mariwan_stock_section': True})
        self.env['mariwan.stock.group']._mariwan_sync()


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    mariwan_stock_group_id = fields.Many2one(
        'mariwan.stock.group', 'Vendor / Category', compute='_compute_mariwan_stock_group_id', store=True,
        index='btree_not_null', help="Main vendor (first in the Purchase tab with its own Stock section) and category.")

    @api.depends('seller_ids.partner_id.mariwan_stock_section', 'seller_ids.sequence', 'categ_id')
    def _compute_mariwan_stock_group_id(self):
        Group = self.env['mariwan.stock.group']
        for product in self:
            vendor = product.seller_ids.sorted(lambda s: (s.sequence, s.id)).partner_id.filtered(
                'mariwan_stock_section')[:1]
            group = Group._mariwan_node(vendor, product.categ_id) if vendor and product.is_storable else Group
            if product.mariwan_stock_group_id != group:
                product.mariwan_stock_group_id = group


class ProductProduct(models.Model):
    _inherit = 'product.product'

    @api.model
    def search_panel_select_range(self, field_name, **kwargs):
        """Stock report panel: every category that has products stays listed under its vendor, whatever else is
        filtered (counts follow the filters); a category without any product (e.g. after its only product moved)
        is not listed. Vendors are always listed (ABRO before its items)."""
        result = super().search_panel_select_range(field_name, **kwargs)
        if field_name == 'mariwan_stock_group_id':
            groups = self.env['mariwan.stock.group']
            keep = set(groups.search([('categ_id', '=', False)]).ids)
            keep.update(group.id for [group] in self.sudo()._read_group(
                [('is_storable', '=', True), ('mariwan_stock_group_id', '!=', False)], ['mariwan_stock_group_id']))
            result['values'] = [v for v in result['values'] if v['id'] in keep]
        return result
