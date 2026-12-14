import { onWillStart, proxy } from "@odoo/owl";

import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { StockKanbanRenderer } from "@stock/components/stock_overview/stock_overview";

/** Client request: Stock and Replenishment cards on the Inventory Overview, next to Receipts / Delivery Orders. */
StockKanbanRenderer.template = "mariwan_order_form.StockKanbanRenderer";

patch(StockKanbanRenderer.prototype, {
    setup() {
        super.setup(...arguments);
        this.mariwanAction = useService("action");
        this.mariwanOrm = useService("orm");
        this.mariwanStock = proxy({ inStock: 0, belowMin: 0, outOfStock: 0, canReplenish: false });
        onWillStart(() => this.mariwanLoadStock());
    },
    async mariwanLoadStock() {
        const base = [["is_storable", "=", true]];
        const [inStock, belowMin, outOfStock, canReplenish] = await Promise.all([
            this.mariwanOrm.searchCount("product.product", [...base, ["qty_available", ">", 0]]),
            this.mariwanOrm.searchCount("product.product", [...base, ["mariwan_below_min", "in", [true]]]),
            this.mariwanOrm.searchCount("product.product", [...base, ["mariwan_out_of_stock", "in", [true]]]),
            user.hasGroup("stock.group_stock_manager"),
        ]);
        Object.assign(this.mariwanStock, { inStock, belowMin, outOfStock, canReplenish });
    },
    mariwanOpenStock(filter) {
        return this.mariwanAction.doAction("stock.action_product_stock_view", {
            additionalContext: filter ? { [`search_default_${filter}`]: 1 } : {},
        });
    },
    mariwanOpenReplenishment() {
        return this.mariwanAction.doAction("stock.action_replenishment");
    },
});
