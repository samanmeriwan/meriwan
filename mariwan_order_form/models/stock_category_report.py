from odoo import fields, models, tools


class MariwanStockCategoryReport(models.Model):
    """Stock analysis, one row per product and warehouse: on hand, reserved (deliveries +
    Order Form holds), free to use, incoming, outgoing and forecast, with the vendor section
    and category for grouping. Feeds the list / pivot report and the Inventory dashboard."""
    _name = 'mariwan.stock.category.report'
    _description = 'Stock Analysis'
    _auto = False
    _order = 'categ_id, product_id, warehouse_id'

    product_id = fields.Many2one('product.product', 'Product', readonly=True)
    categ_id = fields.Many2one('product.category', 'Product Category', readonly=True)
    warehouse_id = fields.Many2one('stock.warehouse', 'Warehouse', readonly=True)
    vendor_id = fields.Many2one('res.partner', 'Vendor', readonly=True,
                                help="Vendor section in the Stock report (Power Stop, ABRO), else the main vendor of the product.")
    uom_id = fields.Many2one('uom.uom', 'Unit', readonly=True)
    on_hand_qty = fields.Float('On Hand', digits='Product Unit', readonly=True)
    delivery_reserved_qty = fields.Float('Reserved (Deliveries)', digits='Product Unit', readonly=True,
                                         help="Reserved by Odoo on delivery orders and transfers.")
    hold_qty = fields.Float('Reserved (Order Form Holds)', digits='Product Unit', readonly=True)
    reserved_qty = fields.Float('Reserved', digits='Product Unit', readonly=True,
                                help="Deliveries + Order Form holds.")
    free_qty = fields.Float('Free to Use', digits='Product Unit', readonly=True,
                            help="On hand - reserved: what can still be sold.")
    incoming_qty = fields.Float('Incoming', digits='Product Unit', readonly=True,
                                help="Confirmed receipts not yet received (purchase orders, returns, transfers in).")
    outgoing_qty = fields.Float('Outgoing', digits='Product Unit', readonly=True,
                                help="Confirmed deliveries not yet shipped (sales orders, transfers out).")
    forecast_qty = fields.Float('Forecast', digits='Product Unit', readonly=True,
                                help="On hand + incoming - outgoing - Order Form holds.")
    shortage_qty = fields.Float('Shortage (To Buy)', digits='Product Unit', readonly=True,
                                help="Demand not covered: outgoing + Order Form holds - on hand - incoming, when positive.")
    shortage_count = fields.Integer('Products Short', readonly=True)
    in_stock_count = fields.Integer('Products in Stock', readonly=True)
    min_qty = fields.Float('Minimum Stock', digits='Product Unit', readonly=True, aggregator=None)
    low_stock = fields.Boolean('Low Stock', readonly=True,
                               help="Total on hand of the product is below its minimum stock.")
    low_stock_count = fields.Integer('Low Stock Products', readonly=True,
                                     help="1 per product below its minimum stock (counted once, not per warehouse).")
    sale_price = fields.Float('Sales Price', digits='Product Price', readonly=True, aggregator=None)
    sale_value = fields.Float('Sales Value', digits='Product Price', readonly=True,
                              help="On hand x Sales Price (UAE price).")
    stock_value = fields.Float('Stock Value', digits='Product Price', readonly=True,
                               groups='mariwan_order_form.group_cost_access',
                               help="On hand x current average cost (incl. landed costs).")

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                WITH quants AS (
                    SELECT q.product_id, l.warehouse_id,
                           SUM(q.quantity) AS on_hand,
                           SUM(q.reserved_quantity) AS reserved,
                           SUM(q.quantity * COALESCE((pp.standard_price ->> q.company_id::text)::numeric, 0)) AS value
                      FROM stock_quant q
                      JOIN stock_location l ON l.id = q.location_id AND l.usage = 'internal'
                      JOIN product_product pp ON pp.id = q.product_id
                     WHERE l.warehouse_id IS NOT NULL
                     GROUP BY q.product_id, l.warehouse_id
                ), holds AS (
                    SELECT product_id, warehouse_id, SUM(quantity) AS held
                      FROM mariwan_reservation
                     WHERE state = 'active'
                     GROUP BY product_id, warehouse_id
                ), pending AS (
                    SELECT m.product_id, m.product_qty,
                           src.warehouse_id AS src_wh, dst.warehouse_id AS dst_wh,
                           src.usage = 'internal' AS src_int, dst.usage = 'internal' AS dst_int
                      FROM stock_move m
                      JOIN stock_location src ON src.id = m.location_id
                      JOIN stock_location dst ON dst.id = m.location_dest_id
                     WHERE m.state NOT IN ('draft', 'done', 'cancel')
                ), incoming AS (
                    SELECT product_id, dst_wh AS warehouse_id, SUM(product_qty) AS qty
                      FROM pending
                     WHERE dst_int AND dst_wh IS NOT NULL AND src_wh IS DISTINCT FROM dst_wh
                     GROUP BY product_id, dst_wh
                ), outgoing AS (
                    SELECT product_id, src_wh AS warehouse_id, SUM(product_qty) AS qty
                      FROM pending
                     WHERE src_int AND src_wh IS NOT NULL AND (NOT dst_int OR dst_wh IS DISTINCT FROM src_wh)
                     GROUP BY product_id, src_wh
                ), rows AS (
                    SELECT pp.id AS product_id, pt.categ_id, pt.uom_id, w.id AS warehouse_id,
                           COALESCE(sg.partner_id, (SELECT si.partner_id FROM product_supplierinfo si
                                                      WHERE si.product_tmpl_id = pt.id
                                                      ORDER BY si.sequence, si.id LIMIT 1)) AS vendor_id,
                           COALESCE(pt.mariwan_min_stock, 0) AS min_qty,
                           pt.list_price,
                           COALESCE(q.on_hand, 0) AS on_hand,
                           COALESCE(q.reserved, 0) AS reserved,
                           COALESCE(q.value, 0) AS value,
                           COALESCE(h.held, 0) AS held,
                           COALESCE(i.qty, 0) AS incoming,
                           COALESCE(o.qty, 0) AS outgoing,
                           ROW_NUMBER() OVER (PARTITION BY pp.id ORDER BY w.sequence, w.id) AS wh_rank
                      FROM product_product pp
                      JOIN product_template pt ON pt.id = pp.product_tmpl_id
                      JOIN stock_warehouse w ON w.active
                           AND (pt.company_id IS NULL OR pt.company_id = w.company_id)
                      LEFT JOIN mariwan_stock_group sg ON sg.id = pt.mariwan_stock_group_id
                      LEFT JOIN quants q ON q.product_id = pp.id AND q.warehouse_id = w.id
                      LEFT JOIN holds h ON h.product_id = pp.id AND h.warehouse_id = w.id
                      LEFT JOIN incoming i ON i.product_id = pp.id AND i.warehouse_id = w.id
                      LEFT JOIN outgoing o ON o.product_id = pp.id AND o.warehouse_id = w.id
                     WHERE pt.is_storable AND pp.active
                ), flagged AS (
                    SELECT *, (min_qty > 0 AND SUM(on_hand) OVER (PARTITION BY product_id) < min_qty) AS low
                      FROM rows
                )
                SELECT product_id * 1000 + warehouse_id AS id,
                       product_id, categ_id, warehouse_id, vendor_id, uom_id,
                       on_hand AS on_hand_qty,
                       reserved AS delivery_reserved_qty,
                       held AS hold_qty,
                       reserved + held AS reserved_qty,
                       GREATEST(on_hand - reserved - held, 0) AS free_qty,
                       incoming AS incoming_qty,
                       outgoing AS outgoing_qty,
                       on_hand + incoming - outgoing - held AS forecast_qty,
                       GREATEST(outgoing + held - on_hand - incoming, 0) AS shortage_qty,
                       CASE WHEN outgoing + held > on_hand + incoming THEN 1 ELSE 0 END AS shortage_count,
                       CASE WHEN on_hand > 0 THEN 1 ELSE 0 END AS in_stock_count,
                       min_qty,
                       low AS low_stock,
                       CASE WHEN low AND wh_rank = 1 THEN 1 ELSE 0 END AS low_stock_count,
                       list_price AS sale_price,
                       on_hand * list_price AS sale_value,
                       value AS stock_value
                  FROM flagged
            )""")
