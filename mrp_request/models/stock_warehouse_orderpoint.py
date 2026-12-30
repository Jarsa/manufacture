# Copyright 2017 ForgeFlow S.L.
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import api, fields, models


class StockWarehouseOrderpoint(models.Model):
    _inherit = "stock.warehouse.orderpoint"

    mrp_request_ids = fields.One2many(
        comodel_name="mrp.request",
        inverse_name="orderpoint_id",
        string="Manufacturing Requests",
        groups="mrp_request.group_mrp_request_user",
    )

    @api.depends("mrp_request_ids.pending_qty", "mrp_request_ids.state")
    def _compute_qty(self):
        """Extend to add the requests, they are part of the forecast"""
        return super()._compute_qty()

    @api.depends("mrp_request_ids.pending_qty", "mrp_request_ids.state")
    def _compute_qty_to_order_computed(self):
        """Extend to recompute the stored quantity with the requests, otherwise
        ordering twice creates two requests."""
        return super()._compute_qty_to_order_computed()

    def _quantity_in_progress(self):
        """Consider the pending quantity of open manufacturing requests as
        quantity in progress, so the replenishment does not propose it
        again."""
        res = super()._quantity_in_progress()
        # sudo: replenishment users may not have access to the requests
        requests_sudo = self.env["mrp.request"].sudo()
        request_groups = requests_sudo._read_group(
            [
                ("orderpoint_id", "in", self.ids),
                ("state", "not in", ["done", "cancel"]),
            ],
            ["orderpoint_id", "product_uom_id"],
            ["pending_qty:sum"],
        )
        for orderpoint, uom, pending_qty_sum in request_groups:
            res[orderpoint.id] += uom._compute_quantity(
                pending_qty_sum, orderpoint.uom_id, round=False
            )
        return res
